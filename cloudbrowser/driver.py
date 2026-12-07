#!/usr/bin/env python3
"""云浏览器驱动：把 KERNEL 云浏览器包装成一套页面操作 API。

设计取舍（对应 docs/CLOUDBROWSER.md）：
  * 控制面用 **REPL**（浏览器 VM 内常驻 Node 运行时 + `browser.*` helper），
    而不是本地 Playwright —— 本机不装 Chromium、不起浏览器、不留出口 IP；
  * 需要 page 级复杂查询时再用 `browser.js(...)`（在页面里求值），
    必要时退回 `playwright/execute`（`backend='execute'`）；
  * 每个方法一次 HTTP 往返，流程编排留在 Python（便于接邮箱池/打码/代理）。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from .kernel_client import KernelClient, KernelError, env

DEFAULT_TIMEOUT_SECONDS = 1800


class CloudBrowserError(RuntimeError):
    """云浏览器操作失败（含远端 JS 抛出的错误信息）。"""


def _q(text: str) -> str:
    """安全地把 Python 字符串塞进 JS 源码。"""
    return json.dumps(text, ensure_ascii=False)


class CloudBrowser:
    """一个 KERNEL 浏览器会话 + 页面操作 API。

    用法::

        with CloudBrowser(name='qf-demo', stealth=True) as b:
            b.goto('https://aws.amazon.com/quick/')
            print(b.text()[:200])
            b.screenshot('debug/demo.png')
    """

    def __init__(self, *, client: KernelClient | None = None,
                 name: str | None = None, stealth: bool = True,
                 headless: bool = False, timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
                 proxy: Any = None, start_url: str | None = None,
                 tags: dict | None = None, debug_dir: str | Path | None = None,
                 log=print) -> None:
        self.client = client or KernelClient.from_env()
        self.name = name
        self.stealth = stealth
        self.headless = headless
        self.timeout_seconds = timeout_seconds
        self.proxy = proxy
        self.start_url = start_url
        self.tags = tags or {}
        self.debug_dir = Path(debug_dir) if debug_dir else Path(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) / "debug"
        self.log = log
        self.session: dict | None = None
        self.session_id: str | None = None

    # ------------------------------------------------------------ 生命周期

    def start(self) -> "CloudBrowser":
        options: dict[str, Any] = {
            "stealth": self.stealth,
            "headless": self.headless,
            "timeout_seconds": self.timeout_seconds,
        }
        if self.name:
            options["name"] = self.name
        if self.start_url:
            options["start_url"] = self.start_url
        if self.tags:
            options["tags"] = self.tags
        proxy = self._normalize_proxy(self.proxy)
        if proxy:
            options["proxy"] = proxy
        self.session = self.client.create_browser(**options)
        self.session_id = self.session.get("session_id")
        self.log(f"[cb] session={self.session_id} stealth={self.stealth} "
                 f"proxy={proxy or 'default'}")
        return self

    def close(self) -> None:
        if self.session_id:
            try:
                self.client.delete_browser(self.session_id)
                self.log(f"[cb] session {self.session_id} deleted")
            except Exception as exc:  # 会话有 idle 超时兜底，删除失败不致命
                self.log(f"[cb] delete failed: {exc}")
            finally:
                self.session = None
                self.session_id = None

    def __enter__(self) -> "CloudBrowser":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    @staticmethod
    def _normalize_proxy(proxy: Any) -> dict | None:
        """支持：None/'default' -> Kernel 默认（stealth 自带）、'direct'、
        {'name':...}/{'id':...}（Kernel 里注册过的代理）、'http://user:pass@host:port'
        这种自有代理则需先在 Kernel 注册（见 scripts/register_kernel_proxy.py）。"""
        if not proxy:
            return None
        if isinstance(proxy, dict):
            return proxy
        p = str(proxy).strip()
        if p in ("default", "direct"):
            return {"mode": p}
        if p.startswith("{"):
            return json.loads(p)
        raise CloudBrowserError(
            f"自有代理 {p!r} 需要以 Kernel 代理资源引用（{{\"name\": \"<proxy-name>\"}}）："
            "先跑 scripts/register_kernel_proxy.py --url <代理URL> --name <名字> 注册，"
            "再用名字引用；或直接传 'default' 使用 Kernel 自带 stealth 出口。")

    # ------------------------------------------------------------ 原语

    def run_raw(self, code: str, timeout_sec: int = 45) -> str:
        """执行 REPL 代码并返回完整文本输出（含 repl.write 的内容）。"""
        if not self.session_id:
            raise CloudBrowserError("会话未启动：先 start() 或用 with 语句")
        resp = self.client.repl(self.session_id, code, timeout_sec=timeout_sec)
        return self.client.repl_text(resp)

    def run(self, code: str, timeout_sec: int = 45) -> Any:
        """在浏览器 VM 的 REPL 里执行 async 代码片段，返回其 JSON 结果。"""
        if not self.session_id:
            raise CloudBrowserError("会话未启动：先 start() 或用 with 语句")
        wrapped = (
            "try { const __r = await (async () => {\n"
            f"{code}\n"
            "})(); repl.write('__R__' + JSON.stringify(__r === undefined ? null : __r)); }"
            " catch (e) { repl.write('__E__' + (e && e.message ? e.message : String(e))); }"
        )
        last_exc: Exception | None = None
        for attempt in range(2):  # 网关偶发 5xx/断连：单次重试
            try:
                resp = self.client.repl(self.session_id, wrapped, timeout_sec=timeout_sec)
                break
            except KernelError as exc:
                last_exc = exc
                if exc.status in (401, 403, 404):
                    raise
                time.sleep(1.5)
        else:
            raise CloudBrowserError(f"REPL 调用失败：{last_exc}")
        text = self.client.repl_text(resp)
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("__E__"):
                raise CloudBrowserError(line[5:])
            if line.startswith("__R__"):
                payload = line[5:]
                try:
                    return json.loads(payload)
                except ValueError:
                    return payload
        raise CloudBrowserError(f"REPL 未返回结果，原始输出：{text[:400]!r}")

    def execute(self, code: str, timeout_sec: int = 60) -> Any:
        """备用控制面：服务端 Playwright execute（每次调用无状态，page 持久）。"""
        return self.client.playwright_run(self.session_id or "", code,
                                          timeout_sec=timeout_sec)

    # ------------------------------------------------------------ 页面操作

    def clear_cookies(self) -> None:
        """尽力清空会话 cookie（云浏览器侧用页面 JS 清非 HttpOnly 的）。"""
        try:
            self.js("(() => { document.cookie.split(';').forEach((c) => {"
                    " const k = c.split('=')[0].trim();"
                    " document.cookie = k + '=;expires=Thu, 01 Jan 1970 00:00:00 GMT;path=/';"
                    " }); return document.cookie; })()")
        except CloudBrowserError as exc:
            self.log(f"[cb] 清 cookie 失败：{exc}")

    def goto(self, url: str, wait_ms: int = 1200) -> dict:
        self.run(f"await browser.gotoUrl({_q(url)}); await browser.waitMs({int(wait_ms)});"
                 " return true;")
        return self.info()

    def info(self) -> dict:
        return self.run("return await browser.pageInfo();") or {}

    def url(self) -> str:
        return str(self.info().get("url", ""))

    def title(self) -> str:
        return str(self.run("return await browser.js('document.title');") or "")

    def js(self, expression: str) -> Any:
        """在页面里求值（expression 是 JS 表达式字符串）。"""
        return self.run(f"return await browser.js({_q(expression)});")

    def text(self) -> str:
        return str(self.js("document.body ? document.body.innerText : ''") or "")

    def html(self, selector: str = "body", limit: int = 4000) -> str:
        snippet = self.js(f"(() => {{ const el = document.querySelector("
                          f"{_q(selector)}); return el ? el.outerHTML : ''; }})()")
        return str(snippet or "")[:limit]

    def exists(self, selector: str) -> bool:
        return bool(self.js(f"!!document.querySelector({_q(selector)})"))

    def visible(self, selector: str) -> bool:
        return bool(self.js(
            "(() => { const el = document.querySelector(%s); if (!el) return false;"
            " const r = el.getBoundingClientRect(); const s = getComputedStyle(el);"
            " return !!(r.width > 0 && r.height > 0 && s.visibility !== 'hidden'"
            " && s.display !== 'none'); })()" % _q(selector)))

    def first_visible(self, selectors: list[str]) -> str | None:
        for sel in selectors:
            try:
                if self.visible(sel):
                    return sel
            except CloudBrowserError:
                continue
        return None

    def click(self, selector: str, timeout_sec: int = 15) -> bool:
        """按选择器点击（REPL 内部走 CDP，视口坐标计算正确）。

        注意：REPL 的 `browser.click` 返回值不代表成败（点到了也可能返回
        false），因此这里「不抛异常即视为成功」。
        """
        try:
            self.run(f"return await browser.click({_q(selector)},"
                     f" {{timeoutSec: {int(timeout_sec)}}});")
            return True
        except CloudBrowserError as exc:
            self.log(f"[cb] click({selector}) 失败：{exc}")
            return False

    def click_button(self, pattern: str, *, tag: str = "button, input[type=submit],"
                                                 " a[role=button], [role=button]",
                     timeout_sec: int = 10) -> str | None:
        """按正则挑可见按钮并点击；返回被点按钮的文本（失败返回 None）。

        比固定 `button[type=submit]` 稳：AWS 页面里 DOM 最前面的 submit 按钮
        往往是隐藏的 cookie 横幅按钮，按「可见 + 文本匹配」筛才点得准。
        """
        mark = (
            "(() => { const re = new RegExp(%s, 'i');"
            " for (const old of document.querySelectorAll('[data-qf-target]'))"
            "   old.removeAttribute('data-qf-target');"
            " const cands = [...document.querySelectorAll(%s)].filter((e) =>"
            "   e.offsetParent !== null && e.getBoundingClientRect().width > 0"
            "   && e.getBoundingClientRect().height > 0);"
            " const el = cands.find((e) => re.test((e.textContent || e.value || '').trim()));"
            " if (!el) return null; el.setAttribute('data-qf-target', '1');"
            " return (el.textContent || el.value || '').trim().slice(0, 40); })()"
            % (_q(pattern), _q(tag)))
        deadline = time.time() + max(timeout_sec, 0.5)
        while True:
            label = self.js(mark)
            if label:
                break
            if time.time() > deadline:
                return None
            time.sleep(0.5)
        return str(label) if self.click('[data-qf-target]',
                                        timeout_sec=max(int(timeout_sec), 8)) else None

    def click_text(self, label: str, *, tag: str = "*", exact: bool = False,
                   timeout_sec: int = 10) -> bool:
        """按可见文本点击：定位元素 → 打 `data-qf-target` 标记 → 用 REPL click 点它。

        不用坐标：KERNEL 的 computer/click_mouse 是窗口屏幕坐标（含浏览器工具栏
        约 87px 偏移），与页面 getBoundingClientRect 的视口坐标混用会点偏。
        """
        pattern = (f"^{re.escape(label)}$" if exact else re.escape(label))
        label_text = self.click_button(pattern, tag=tag or "*",
                                       timeout_sec=timeout_sec)
        return label_text is not None

    def mouse_click(self, x: int, y: int) -> dict:
        return self.client._request(
            "POST", f"/browsers/{self.session_id}/computer/click_mouse",
            {"x": int(x), "y": int(y)})

    def press(self, key: str) -> None:
        self.run(f"await browser.pressKey({_q(key)}); return true;")

    def type_text(self, text: str) -> None:
        self.run(f"await browser.typeText({_q(text)}); return true;")

    def set_input(self, selector: str, text: str, *, timeout_sec: int = 20) -> bool:
        """React 受控输入框的可靠写入（三层，逐层回读校验）。

        L1 `browser.fillInput()`：REPL 内置，物理按键式输入 + input 事件，
           受控组件能吃到值（AWS 的 profile.aws.amazon.com 这类 SPA 必须用它）。
        L2 原生 setter + 派发 input/change：React 的经典兼容写法。
        L3 聚焦 + 全选 + `Input.insertText`：最后的兜底（DOM 有值但 React 状态
           可能为空，因此只在前两层都失败时用）。
        每次写完都回读 `el.value`；读不到（非普通 input）视为成功。
        """
        def read_back():
            try:
                return self.js("(() => { const el = document.querySelector(%s);"
                               " return el && 'value' in el ? el.value : null; })()"
                               % _q(selector))
            except CloudBrowserError:
                return None

        try:
            self.run(f"await browser.fillInput({_q(selector)}, {_q(text)}); return true;")
        except CloudBrowserError as exc:
            self.log(f"[cb] fillInput 失败（{exc}），尝试原生 setter")
        value = read_back()
        if value is None or value == text:
            return True

        try:
            value = self.js(
                "(() => { const el = document.querySelector(%s);"
                " if (!el) return null;"
                " const proto = el instanceof HTMLTextAreaElement"
                "   ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;"
                " const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;"
                " setter.call(el, %s);"
                " el.dispatchEvent(new Event('input', {bubbles: true}));"
                " el.dispatchEvent(new Event('change', {bubbles: true}));"
                " return el.value; })()" % (_q(selector), _q(text)))
        except CloudBrowserError as exc:
            self.log(f"[cb] 原生 setter 失败（{exc}）")
            value = None
        if value is None or value == text:
            return True

        self.click(selector, timeout_sec=15)
        try:
            self.press("Control+a")
        except CloudBrowserError:
            pass
        self.type_text(text)
        time.sleep(0.3)
        value = read_back()
        return value is None or value == text

    def wait_for(self, selector: str, timeout_sec: int = 30,
                 poll: float = 1.0) -> bool:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            try:
                if self.visible(selector):
                    return True
            except CloudBrowserError:
                pass
            time.sleep(poll)
        return False

    def wait_any(self, selectors: list[str], timeout_sec: int = 30,
                 poll: float = 1.0) -> str | None:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            hit = self.first_visible(selectors)
            if hit:
                return hit
            time.sleep(poll)
        return None

    def wait_text(self, needles: list[str] | tuple[str, ...],
                  timeout_sec: int = 30, poll: float = 1.5) -> str | None:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            try:
                body = self.text().lower()
            except CloudBrowserError:
                body = ""
            for needle in needles:
                if needle.lower() in body:
                    return needle
            time.sleep(poll)
        return None

    def dismiss_cookie_banner(self) -> bool:
        """AWS 的 cookie 同意横幅常在流程中途弹出抢焦点，见到就点掉。"""
        for pattern in (r"^decline$", r"^accept$"):
            try:
                got = self.click_button(pattern, tag="button, a", timeout_sec=1)
                if got:
                    time.sleep(0.4)
                    return True
            except CloudBrowserError:
                continue
        return False

    def click_continue(self) -> bool:
        """点「继续/提交」：按可见文本匹配，避开隐藏的 cookie 横幅按钮。"""
        try:
            self.dismiss_cookie_banner()
        except Exception:
            pass
        for pattern in (r"^continue with email$", r"^continue$", r"^next$",
                        r"^submit$", r"^sign in$", r"^create account$",
                        r"^verify$", r"^send code$", r"^get started$"):
            got = self.click_button(pattern)
            if got:
                return True
        return False

    # ------------------------------------------------------------ 标签页

    def tabs(self) -> list[dict]:
        return self.run("return await browser.listTabs();") or []

    def new_tab(self, url: str = "about:blank") -> str:
        return str(self.run(f"return await browser.newTab({_q(url)});") or "")

    def switch_tab(self, target: Any) -> Any:
        tid = target.get("targetId") if isinstance(target, dict) else target
        return self.run(f"return await browser.switchTab({_q(str(tid))});")

    def current_tab(self) -> dict:
        return self.run("return await browser.currentTab();") or {}

    def close_tab(self, target: Any | None = None) -> Any:
        if target is None:
            return self.run("return await browser.closeTab();")
        tid = target.get("targetId") if isinstance(target, dict) else target
        return self.run(f"return await browser.closeTab({_q(str(tid))});")

    def wait_tab_url(self, needle: str, timeout_sec: int = 60,
                     poll: float = 1.5) -> str | None:
        """在所有标签页里找 URL 命中 needle 的那个（AWS 会开新标签页）。"""
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            for tab in self.tabs():
                if needle in str(tab.get("url", "")):
                    self.switch_tab(tab)
                    return str(tab.get("url"))
            time.sleep(poll)
        return None

    # ------------------------------------------------------------ 取证

    def screenshot(self, path: str | Path | None = None, *,
                   full_page: bool = False, source: str = "page") -> str | None:
        """截图落盘。

        source='page' 用页面级 `browser.captureScreenshot()`（VM 内落盘再取回），
        首帧渲染前也能拿到正确的页面；失败则回退系统级 computer/screenshot。
        """
        if path is None:
            self.debug_dir.mkdir(parents=True, exist_ok=True)
            path = self.debug_dir / f"{int(time.time())}-{self.session_id}.png"
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if source == "page":
            try:
                vm_path = "/tmp/qf-shot.png"
                out = self.run_raw(
                    f"repl.write(await browser.captureScreenshot({_q(vm_path)},"
                    f" {str(bool(full_page)).lower()}));")
                vm_path = (out.strip().splitlines() or [vm_path])[-1].strip() or vm_path
                data = self.client.read_file(self.session_id or "", vm_path)
                if data[:4] == b"\x89PNG" and len(data) > 1000:
                    target.write_bytes(data)
                    return str(target)
                self.log(f"[cb] page screenshot unusable ({len(data)} bytes), "
                         "falling back to computer/screenshot")
            except Exception as exc:
                self.log(f"[cb] page screenshot failed: {exc}")
        try:
            self.client.screenshot(self.session_id or "", path=target)
            return str(target)
        except Exception as exc:
            self.log(f"[cb] screenshot failed: {exc}")
            return None
