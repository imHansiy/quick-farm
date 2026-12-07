#!/usr/bin/env python3
"""本地 Playwright 后端：与 `CloudBrowser` 同名的 API，便于流程层零改动切换。

为什么会有这个后端：KERNEL 云浏览器只接受「在 KERNEL 里注册过的代理资源」
（`{id}`/`{name}`），不能直连裸代理 URL；而注册需要指定出口（例如 bringyour 的
住宅代理）时，本地 Chromium + `context(proxy=...)` 是最直接的做法。

    python3 register.py --backend local --proxy 'https://<host>:<port>' ...

注意：本地后端会重新引入 Chromium 依赖与本机出口（走代理时出口是代理）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

DEFAULT_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


class LocalBrowserError(RuntimeError):
    """本地浏览器操作失败。"""


# 与 driver.py 里同名方法语义保持一致
def _q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def probe_proxy_geo(proxy_url: str, timeout: float = 15.0) -> dict:
    """用 curl 经代理取出口 IP / 国家 / 时区（对齐浏览器时区用）。"""
    curl = "curl"
    for target in ("http://ip-api.com/json?fields=status,countryCode,timezone,query",
                   "https://ipwho.is/"):
        try:
            r = subprocess.run(
                [curl, "-sS", "-x", proxy_url, "--max-time", str(int(timeout)),
                 "-A", DEFAULT_UA, target],
                capture_output=True, text=True, timeout=timeout + 5)
            data = json.loads(r.stdout or "{}")
        except Exception:
            continue
        ip = data.get("query") or data.get("ip")
        tz = data.get("timezone")
        if isinstance(tz, dict):
            tz = tz.get("id")
        if ip or tz:
            return {"ip": ip, "country": data.get("countryCode") or data.get("country_code"),
                    "timezone": tz}
    return {}


class LocalBrowser:
    """本地 Chromium（Playwright）实现，接口对齐 cloudbrowser.CloudBrowser。"""

    def __init__(self, *, name: str | None = None, stealth: bool = True,
                 headless: bool = True, timeout_seconds: int = 1800,
                 proxy: Any = None, viewport: dict | None = None,
                 debug_dir: str | Path | None = None,
                 timezone_id: str | None = None, locale: str = "en-US",
                 user_agent: str | None = None, log=print) -> None:
        self.name = name
        self.stealth = stealth
        self.headless = headless
        self.timeout_seconds = timeout_seconds
        raw_proxy = str(proxy).strip() if proxy else ""
        self.proxy_url = None if raw_proxy in ("", "default", "direct") else raw_proxy
        self.viewport = viewport or {"width": 1440, "height": 900}
        self.debug_dir = Path(debug_dir) if debug_dir else Path("debug")
        self.timezone_id = timezone_id
        self.locale = locale
        self.user_agent = user_agent or DEFAULT_UA
        self.log = log
        self.session_id = f"local-{os.getpid()}-{int(time.time())}"
        self._pw = None
        self._browser = None
        self.context = None
        self.page = None
        self.geo: dict = {}

    # ------------------------------------------------------------ 生命周期

    def start(self) -> "LocalBrowser":
        from playwright.sync_api import sync_playwright
        if self.proxy_url:
            self.geo = probe_proxy_geo(self.proxy_url)
            if self.geo:
                self.log(f"[local] 代理出口 {self.geo.get('ip')} "
                         f"({self.geo.get('country')}) tz={self.geo.get('timezone')}")
        self._pw = sync_playwright().start()
        launch: dict[str, Any] = {
            "headless": self.headless,
            "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox",
                     "--disable-dev-shm-usage"],
            "ignore_default_args": ["--enable-automation"],
        }
        self._browser = self._pw.chromium.launch(**launch)
        ctx_kwargs: dict[str, Any] = {
            "user_agent": self.user_agent,
            "viewport": self.viewport,
            "locale": self.locale,
            "timezone_id": self.timezone_id or self.geo.get("timezone") or "America/New_York",
        }
        if self.proxy_url:
            from urllib.parse import urlparse, unquote
            u = urlparse(self.proxy_url)
            server = f"{u.scheme}://{u.hostname}:{u.port or 443}"
            ctx_kwargs["proxy"] = {"server": server, **(
                {"username": unquote(u.username), "password": unquote(u.password or "")}
                if u.username else {})}
        self.context = self._browser.new_context(**ctx_kwargs)
        self.context.set_default_timeout(30000)
        self.context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
            if (!window.chrome) window.chrome = {runtime: {}};
        """)
        self.context.route("**/*", lambda route: route.abort()
                           if route.request.resource_type == "media" else route.continue_())
        self.page = self.context.new_page()
        self.log(f"[local] 会话 {self.session_id} headless={self.headless} "
                 f"proxy={'yes' if self.proxy_url else 'no'}")
        return self

    def close(self) -> None:
        for closer in (getattr(self, "_browser", None), getattr(self, "_pw", None)):
            try:
                if closer:
                    closer.close() if hasattr(closer, "close") else closer.stop()
            except Exception:
                pass
        self._browser = self._pw = None

    def __enter__(self) -> "LocalBrowser":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------ 原语

    def run_raw(self, code: str, timeout_sec: int = 45) -> str:
        """兼容云浏览器接口：把表达式当页面 JS 求值并返回 JSON 文本。"""
        return json.dumps(self.js(code), ensure_ascii=False)

    def run(self, code: str, timeout_sec: int = 45) -> Any:
        m = re.search(r"browser\.js\((.*)\)", code, re.S)
        if m:
            return self.js(json.loads(m.group(1).strip().rstrip(";")))
        raise LocalBrowserError(f"本地后端不支持该 REPL 片段：{code[:80]}")

    def execute(self, code: str, timeout_sec: int = 60) -> Any:
        raise LocalBrowserError("本地后端没有 playwright_execute（云端专有）")

    # ------------------------------------------------------------ 页面操作

    # ------------------------------------------------------------ 导航竞态重试

    TRANSIENT_ERRORS = ("Execution context was destroyed", "Target closed",
                        "Frame was detached", "Navigation interrupted",
                        "Execution context is not available")

    def _retry(self, fn, *args, **kwargs):
        """页面跳转时 Playwright 会抛「执行上下文被销毁」之类的瞬时错误，重试即可。"""
        last: Exception | None = None
        for i in range(4):
            try:
                return fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                if any(t in str(exc) for t in self.TRANSIENT_ERRORS):
                    last = exc
                    time.sleep(0.8 + i * 0.7)
                    continue
                raise
        raise last  # type: ignore[misc]


    def clear_cookies(self) -> None:
        try:
            self.context.clear_cookies()
            self.log("[local] 已清空会话 cookie")
        except Exception as exc:
            self.log(f"[local] 清 cookie 失败：{exc}")

    def goto(self, url: str, wait_ms: int = 1200) -> dict:
        self.page.goto(url, wait_until="domcontentloaded", timeout=90000)
        self.page.wait_for_timeout(wait_ms)
        return self.info()

    def info(self) -> dict:
        return {"url": self.page.url, "title": self.page.title()}

    def url(self) -> str:
        try:
            return self.page.url
        except Exception:
            return ""

    def title(self) -> str:
        return self.page.title()

    def js(self, expression: str) -> Any:
        return self._retry(self.page.evaluate, expression)

    def text(self) -> str:
        try:
            return self._retry(self.page.inner_text, "body")
        except Exception:
            return ""

    def exists(self, selector: str) -> bool:
        return self.page.locator(selector).count() > 0

    def visible(self, selector: str) -> bool:
        try:
            return self.page.locator(selector).first.is_visible()
        except Exception:
            return False

    def first_visible(self, selectors: list[str]) -> str | None:
        for sel in selectors:
            if self.visible(sel):
                return sel
        return None

    def click(self, selector: str, timeout_sec: int = 15) -> bool:
        try:
            self._retry(lambda: self.page.locator(selector).first.click(
                timeout=timeout_sec * 1000))
            return True
        except Exception as exc:
            self.log(f"[local] click({selector}) 失败：{exc}")
            return False

    def click_button(self, pattern: str, *,
                     tag: str = "button, input[type=submit], a[role=button], [role=button]",
                     timeout_sec: int = 10) -> str | None:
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
        pattern = (f"^{re.escape(label)}$" if exact else re.escape(label))
        return self.click_button(pattern, tag=tag or "*", timeout_sec=timeout_sec) is not None

    def press(self, key: str) -> None:
        self._retry(lambda: self.page.keyboard.press(key))

    def type_text(self, text: str) -> None:
        self._retry(lambda: self.page.keyboard.type(text, delay=45))

    def set_input(self, selector: str, text: str, *, timeout_sec: int = 20) -> bool:
        """三级写入，逐级回读校验。

        L1 真实按键输入（click → 全选 → 逐字 type）：AWS 的 React 表单只认这种，
           `fill()` 写进去的值它当作没填（密码页会报 invalid password / must match）。
        L2 `fill()`：普通表单更稳更快。
        L3 原生 setter + 派发 input/change。
        """
        loc = self.page.locator(selector).first

        def read_back() -> str | None:
            try:
                return loc.input_value(timeout=1500)
            except Exception:
                return None

        # L1 逐字打字
        try:
            loc.click(timeout=timeout_sec * 1000)
            self.page.keyboard.press("Control+a")
            self.page.keyboard.type(text, delay=45)
            value = read_back()
            if value is None or value == text:
                return True
        except Exception as exc:
            self.log(f"[local] 逐字输入失败（{exc}），退回 fill")
        # L2 fill
        try:
            loc.fill("", timeout=timeout_sec * 1000)
            loc.fill(text, timeout=timeout_sec * 1000)
            value = read_back()
            if value is None or value == text:
                return True
        except Exception as exc:
            self.log(f"[local] fill 失败（{exc}），退回原生 setter")
        # L3 原生 setter + 事件
        try:
            self.page.evaluate(
                "([sel, val]) => { const el = document.querySelector(sel);"
                " if (!el) return null;"
                " const proto = el instanceof HTMLTextAreaElement"
                "   ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;"
                " Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, val);"
                " el.dispatchEvent(new Event('input', {bubbles: true}));"
                " el.dispatchEvent(new Event('change', {bubbles: true}));"
                " return el.value; }", [selector, text])
        except Exception as exc:
            self.log(f"[local] 原生 setter 失败：{exc}")
        value = read_back()
        return value is None or value == text

    def wait_for(self, selector: str, timeout_sec: int = 30, poll: float = 1.0) -> bool:
        try:
            self.page.locator(selector).first.wait_for(state="visible",
                                                       timeout=timeout_sec * 1000)
            return True
        except Exception:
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
            body = self.text().lower()
            for needle in needles:
                if needle.lower() in body:
                    return needle
            time.sleep(poll)
        return None

    def dismiss_cookie_banner(self) -> bool:
        for pattern in (r"^decline$", r"^accept$"):
            if self.click_button(pattern, tag="button, a", timeout_sec=1):
                time.sleep(0.4)
                return True
        return False

    def click_continue(self) -> bool:
        try:
            self.dismiss_cookie_banner()
        except Exception:
            pass
        for pattern in (r"^continue with email$", r"^continue$", r"^next$",
                        r"^submit$", r"^sign in$", r"^create account$",
                        r"^verify$", r"^send code$", r"^get started$"):
            if self.click_button(pattern):
                return True
        return False

    # ------------------------------------------------------------ 标签页

    def tabs(self) -> list[dict]:
        return [{"targetId": f"page-{i}", "url": p.url}
                for i, p in enumerate(self.context.pages)]

    def _page_by_target(self, target: Any):
        tid = target.get("targetId") if isinstance(target, dict) else str(target)
        m = re.match(r"page-(\d+)", str(tid) or "")
        if m:
            pages = self.context.pages
            idx = int(m.group(1))
            if idx < len(pages):
                return pages[idx]
        return None

    def new_tab(self, url: str = "about:blank") -> str:
        page = self.context.new_page()
        if url and url != "about:blank":
            page.goto(url, wait_until="domcontentloaded", timeout=90000)
        return f"page-{self.context.pages.index(page)}"

    def switch_tab(self, target: Any) -> Any:
        page = self._page_by_target(target)
        if page:
            page.bring_to_front()
            self.page = page
            return True
        return False

    def current_tab(self) -> dict:
        return {"targetId": f"page-{self.context.pages.index(self.page)}",
                "url": self.page.url}

    def close_tab(self, target: Any | None = None) -> Any:
        page = self._page_by_target(target) if target is not None else self.page
        if page and len(self.context.pages) > 1:
            page.close()
            self.page = self.context.pages[-1]
            return True
        return False

    def wait_tab_url(self, needle: str, timeout_sec: int = 60,
                     poll: float = 1.5) -> str | None:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            for i, page in enumerate(self.context.pages):
                if needle in page.url:
                    page.bring_to_front()
                    self.page = page
                    return page.url
            time.sleep(poll)
        return None

    # ------------------------------------------------------------ 取证

    def screenshot(self, path: str | Path | None = None, *,
                   full_page: bool = False, source: str = "page") -> str | None:
        if path is None:
            self.debug_dir.mkdir(parents=True, exist_ok=True)
            path = self.debug_dir / f"{int(time.time())}-{self.session_id}.png"
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.page.screenshot(path=str(target), full_page=full_page)
            return str(target)
        except Exception as exc:
            self.log(f"[local] screenshot 失败：{exc}")
            return None
