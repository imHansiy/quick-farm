#!/usr/bin/env python3
"""AWS Quick 邮箱注册流程（云浏览器版）。

这里把已知的坑直接写进流程，而不是留给使用者临场判断：

K1  公共临时邮箱域名会被 AWS 拒绝（ERR-837）—— 邮箱层 `mailpool` 在 `acquire()`
    之前就用 `assert_usable_domain()` 拦掉，必须自有域名（CF 临时邮箱）或真实
    Outlook 池地址。
K2  2026-11-27 起，从 Quick 落地页「免费试用」入口注册，走到「创建密码」之后
    会弹手机号短信验证。绕法：先走 **Create account**（builderId 注册入口）建
    AWS 账号，**填完密码就关掉/离开**（账号已建立并登录），再回到 Quick 页面点
    免费试用 —— 此时是已登录态，直接进工作区，不弹手机验证。
    对应本文件：PHASE A 走 `signin.aws.amazon.com/signup?request_type=builderId`，
    `password_submit='close'`（默认）填完密码不提交就切走；PHASE B 才去 Quick。
K3  真弹了手机号/绑卡闸门就**停手记录**（`phone_gate`），不要反复硬试——
    重复尝试只会抬高风控等级，后续换短信平台（本项目不含自动接码）。
K4  Builder ID 半途失败后重跑必须复用同一密码，否则登录态对不上。
K5  cookie  Consent 横幅会在流程中途弹出抢焦点，输入被吃掉；每个关键输入后
    都要回读校验（driver.set_input 已内置）。
K6  成功判定：URL 命中 `quick.aws.com/sn/account/<id>` 或 `quick.aws.com/**/start`，
    或出现 "Your account is ready" 引导页（记为 bootstrap_pending）。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any


def js_str(value: str) -> str:
    """安全地把字符串嵌进 JS 源码。"""
    return json.dumps(value, ensure_ascii=False)

SIGNUP_URL = "https://signin.aws.amazon.com/signup?request_type=builderId"
QUICK_TRIAL_URL = "https://aws.amazon.com/quick/"

EMAIL_SELECTORS = [
    "input#email-address",
    'input[placeholder*="Enter your email" i]',
    'input[type="email"]',
    'input[name="email"]',
    'input[placeholder*="example.com" i]',
    "#email",
]
OTP_SELECTORS = [
    'input[placeholder*="6-digit" i]',
    'input[name="code"]',
    'input[name*="code" i]',
    'input[autocomplete="one-time-code"]',
]
PASSWORD_SELECTORS = ['input[type="password"]']
CONTINUE_SELECTORS = [
    'button:has-text("Continue")',
    'input[type="submit"]',
    'button[type="submit"]',
]

PHONE_GATE_NEEDLES = (
    "phone number", "mobile number", "verify your phone",
    "we need to verify", "verification code sent to your phone",
    "add a payment method", "credit card", "billing information",
)
BLOCKED_NEEDLES = ("err-837", "issue with your builder id", "invalid email")
ACCOUNT_URL_RE = re.compile(r"quick\.aws\.com/sn/account/(\d+)")

# 工作区/账号就绪判定要轮询几分钟（Quick 侧初始化慢）
WORKSPACE_TIMEOUT_S = 360


class SignupError(RuntimeError):
    """注册流程失败；带 stop_reason 便于落库统计。"""

    def __init__(self, message: str, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def _body_lower(browser) -> str:
    try:
        return browser.text().lower()
    except Exception:
        return ""


def _assert_not_blocked(browser) -> None:
    body = _body_lower(browser)
    for needle in ("err-837", "issue with your builder id"):
        if needle in body:
            raise SignupError(
                f"AWS 拒绝了这次注册（{needle}）：多为邮箱域名信誉不足"
                "（公共临时邮箱域名必被拒），换自有域名邮箱重试。", "err_837")
    if "invalid email" in body:
        raise SignupError("AWS 认为邮箱无效（invalid email）", "invalid_email")


def _submit_email(browser, email: str, log=print) -> None:
    selector = browser.wait_any(EMAIL_SELECTORS, timeout_sec=60)
    if not selector:
        raise SignupError("找不到邮箱输入框（落地页未加载或结构变化）", "no_email_input")
    if not browser.set_input(selector, email):
        raise SignupError("邮箱输入回读不一致（焦点被抢）", "email_input_lost")
    if not browser.click_continue():
        raise SignupError("邮箱页没有找到可点的 Continue", "no_continue")

    # 提交是否真的推进：邮箱框消失，或值被清空重填
    for attempt in range(2):
        deadline = time.time() + 40
        while time.time() < deadline:
            time.sleep(2)
            try:
                if not browser.visible(selector):
                    return
                value = browser.js(
                    "(() => { const el = document.querySelector(" + js_str(selector) + ");"
                    " return el && 'value' in el ? el.value : null; })()")
                if value and value != email:
                    return
            except Exception:
                return
        if attempt == 0:
            log("[retry] 邮箱提交被弹回，用回车重试")
            browser.set_input(selector, email)
            browser.press("Enter")
        else:
            raise SignupError("邮箱提交连续被弹回（可能触发 bot 校验）", "email_bounced")


def _mark_name_input(browser) -> str | None:
    """定位姓名输入框并打标记，返回可用于 click/set_input 的选择器。"""
    found = browser.js(
        "(() => { const inputs = [...document.querySelectorAll('input')];"
        " const el = inputs.find((e) => { const t = (e.type || 'text').toLowerCase();"
        "   const ph = (e.placeholder || '').toLowerCase();"
        "   return (t === 'text' || t === '') && !ph.includes('email')"
        "     && !ph.includes('digit') && e.offsetParent !== null; });"
        " if (!el) return null; el.setAttribute('data-qf-name', '1');"
        " return el.name || el.id || 'text'; })()")
    return '[data-qf-name="1"]' if found else None


def _on_name_page(browser) -> str | None:
    """只在确认是姓名页时才返回输入框选择器（避免把姓名填进别的框）。"""
    body = _body_lower(browser)
    if "enter your name" not in body:
        try:
            if not browser.js("!!document.querySelector('input[name=\"name\"]')"):
                return None
        except Exception:
            return None
    return _mark_name_input(browser)


def _input_fingerprint(browser) -> str:
    try:
        return str(browser.js(
            "[...document.querySelectorAll('input')].filter(e => e.offsetParent !== null)"
            ".slice(0, 12).map((e) => (e.type || 'text') + ':'"
            " + (e.name || e.id || e.getAttribute('aria-label') || e.placeholder || ''))"
            ".join(' | ')") or "")
    except Exception:
        return "?"


def _mark_inputs(browser, *, only=None) -> list[dict]:
    """把可见输入框打上 data-qf-idx 标记并返回其属性，便于按语义填值。"""
    script = (
        "(() => { const out = [];"
        " const list = [...document.querySelectorAll('input,select')].filter("
        "   (e) => e.offsetParent !== null && !['hidden','checkbox','radio','submit','button']"
        "     .includes((e.type || 'text').toLowerCase()));"
        " list.forEach((e, i) => { e.setAttribute('data-qf-idx', String(i));"
        "   out.push({idx: i, tag: e.tagName.toLowerCase(),"
        "     type: (e.type || (e.tagName === 'SELECT' ? 'select' : 'text')).toLowerCase(),"
        "     name: e.name || '', id: e.id || '', ph: e.placeholder || '',"
        "     aria: e.getAttribute('aria-label') || '', val: e.value || ''}); });"
        " return out; })()")
    return browser.js(script) or []


def _fill_account_creation(browser, username: str, password: str, log=print) -> dict:
    """处理「创建用户名 + 密码」页（state= get-verified-username）。"""
    out = {"username": False, "password": False}
    fields = _mark_inputs(browser)
    log(f"[create] 输入框：{[(f['idx'], f['type'], f['name'] or f['id'], f['ph'][:18]) for f in fields]}")
    text_sel = password_sel = None
    for f in fields:
        hint = f"{f['name']} {f['id']} {f['ph']} {f['aria']}".lower()
        if f["type"] in ("password",) and password_sel is None:
            password_sel = f'input[data-qf-idx="{f["idx"]}"]'
        elif f["type"] in ("text", "email") and text_sel is None and "email" not in hint:
            text_sel = f'input[data-qf-idx="{f["idx"]}"]'
    if text_sel:
        out["username"] = bool(browser.set_input(text_sel, username))
    for f in fields:
        if f["type"] == "password":
            browser.set_input(f'input[data-qf-idx="{f["idx"]}"]', password)
            out["password"] = True
    if password_sel is None:
        for sel in PASSWORD_SELECTORS:
            if browser.first_visible([sel]):
                browser.set_input(sel, password)
                out["password"] = True
                break
    # 密码框用「重新标记 + 逐个回读」的方式填，绕开重渲染导致的错位
    if password:
        lens = _fill_password_pair(browser, password, log=log)
        out["password_lens"] = lens
    browser.click_continue()
    time.sleep(2)
    after = _mark_inputs(browser)
    out["after"] = [(f["idx"], f["type"], (f["val"] or "")[:6]) for f in after]
    try:
        out["validation"] = browser.js(
            "[...document.querySelectorAll('div,span,p,li')]"
            ".filter((e) => e.offsetParent !== null"
            " && /invalid|must match|requirement|already|error/i.test(e.textContent || ''))"
            ".map((e) => (e.textContent || '').trim().slice(0, 60)).slice(0, 8)")
    except Exception:
        out["validation"] = []
    log(f"[create] 填后状态：{out['after']} 校验提示={out['validation']}")
    return out


def _fill_password_pair(browser, password: str, log=print) -> list[int]:
    """把页面上所有可见密码框填成同一密码，逐个回读校验（最多 3 轮）。

    AWS 这个页面每次输入都会重渲染 input 元素，所以必须**每次重新标记**再写，
    不能缓存选择器——否则第二个框会写到已经被替换掉的旧节点上（表现为只进去
    前几个字符）。
    """

    def mark() -> int:
        return int(browser.js(
            "(() => { const ps = [...document.querySelectorAll('input[type=password]')]"
            ".filter((e) => e.offsetParent !== null);"
            " ps.forEach((e, i) => e.setAttribute('data-qf-pw', String(i)));"
            " return ps.length; })()") or 0)

    def values() -> list:
        return browser.js(
            "[...document.querySelectorAll('input[type=password]')]"
            ".filter((e) => e.offsetParent !== null).map((e) => e.value)") or []

    count = mark()
    log(f"[create] 可见密码框 {count} 个")
    for idx in range(count):
        for attempt in range(3):
            if mark() <= idx:
                break
            sel = f'input[data-qf-pw="{idx}"]'
            browser.click(sel)
            time.sleep(0.25)
            browser.press("Control+a")
            browser.type_text(password)
            time.sleep(0.5)
            val = browser.js(
                "(() => { const e = document.querySelector(%s);"
                " return e ? e.value : null; })()" % js_str(sel))
            if val == password:
                break
            log(f"[create] 密码框 {idx} 第 {attempt + 1} 次回读不符"
                f"（{str(val)[:8]}）")
    return [len(v or "") for v in values()]


def _wait_leave_signup(browser, log=print, timeout_s: int = 90) -> str:
    """等建号页离开 signin.aws（成功才继续 Phase B）。"""
    _wait_leave_signup._last = ""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            url = browser.url()
        except Exception:
            time.sleep(2)
            continue
        if "signin.aws" not in url or "/signup" not in url:
            return url
        body = _body_lower(browser)
        if body != _wait_leave_signup._last:
            _wait_leave_signup._last = body
            if any(n in body for n in ("already exists", "invalid", "error", "must match")):
                log(f"[create] 页面提示：{body[:160]}")
        time.sleep(3)
    try:
        return browser.url()
    except Exception:
        return ""


def _handle_step_pages(browser, mail, box, name: str, after_ts: float,
                       log=print, deadline_s: int = 600) -> bool:
    """name / OTP 两页可能任意顺序出现；返回是否已到密码页。

    每一步都带「填完没推进就重试」的兜底：AWS 的 SPA 偶尔吞掉一次点击。
    """
    name_done = otp_done = False
    resend_clicked = False
    name_submits = otp_submits = 0
    last_submit = 0.0
    last_log = 0.0
    deadline = time.time() + deadline_s
    while time.time() < deadline:
        if browser.first_visible(PASSWORD_SELECTORS):
            return True
        _assert_not_blocked(browser)
        now = time.time()
        if now - last_log > 12:
            last_log = now
            log(f"[step] url={browser.url()} name={name_done} otp={otp_done} "
                f"inputs={_input_fingerprint(browser)}")

        # --- 验证码页
        otp_sel = browser.first_visible(OTP_SELECTORS)
        if otp_sel:
            if not otp_done and not resend_clicked:
                # 有些流程要先点「发送验证码」才会真发信；先等一轮再补点
                code = mail.wait_code(box, after_ts=after_ts, timeout=75)
                if not code:
                    clicked = False
                    for pattern in (r"^send code$", r"^send a code$", r"^resend$",
                                    r"resend code", r"send verification code",
                                    r"send new code", r"^\s*send\s*$"):
                        if browser.click_button(pattern, timeout_sec=3):
                            clicked = True
                            log(f"[otp] 点了重发按钮（{pattern}）")
                            break
                    resend_clicked = clicked
                    code = mail.wait_code(box, after_ts=after_ts, timeout=180)
                if not code:
                    raise SignupError("等待邮箱验证码超时", "otp_timeout")
                log("[otp] 收到验证码，回填")
                if not browser.set_input(otp_sel, code):
                    raise SignupError("验证码输入失败", "otp_input_lost")
                browser.click_continue()
                otp_done, otp_submits, last_submit = True, 1, now
                time.sleep(3)
                continue
            if otp_submits < 3 and now - last_submit > 20:
                log(f"[retry] 验证码页未推进，重试提交（{otp_submits + 1}/3）")
                browser.click_continue()
                otp_submits += 1
                last_submit = now
                time.sleep(3)
                continue

        # --- 姓名页
        name_sel = _on_name_page(browser)
        if name_sel:
            if not name_done:
                if not browser.set_input(name_sel, name):
                    raise SignupError("姓名输入失败", "name_input_lost")
                browser.click_continue()
                name_done, name_submits, last_submit = True, 1, now
                log("[name] 已填姓名并提交")
                time.sleep(3)
                continue
            if name_submits < 3 and now - last_submit > 15:
                log(f"[retry] 姓名页未推进，重试提交（{name_submits + 1}/3）")
                browser.click_continue()
                name_submits += 1
                last_submit = now
                time.sleep(3)
                continue
        time.sleep(2)
    return bool(browser.first_visible(PASSWORD_SELECTORS))


def _fill_password(browser, password: str, mode: str, log=print) -> dict:
    """填密码。mode='close' 时填完就走（K2 默认），不提交。"""
    selector = browser.wait_any(PASSWORD_SELECTORS, timeout_sec=90)
    if not selector:
        _assert_not_blocked(browser)
        raise SignupError("密码页始终没出现", "password_page_missing")
    # 给每个密码框打上 data-qf 标记，避免依赖 nth/XPath 选择器
    count = int(browser.js(
        "(() => { const els = [...document.querySelectorAll('input[type=\"password\"]')];"
        " els.forEach((e, i) => e.setAttribute('data-qf', String(i)));"
        " return els.length; })()") or 1)
    for idx in range(min(int(count), 2)):
        sel = f'input[type="password"][data-qf="{idx}"]'
        try:
            if not browser.set_input(sel, password):
                log(f"[warn] 密码框 {idx} 回读不一致")
        except Exception as exc:
            raise SignupError(f"密码框写入失败：{exc}", "password_input_lost")
    out = {"password_set": True, "submitted": False}
    if mode == "continue":
        browser.click_continue()
        out["submitted"] = True
        gate = browser.wait_text(PHONE_GATE_NEEDLES, timeout_sec=25)
        if gate:
            out["phone_gate"] = gate
            log(f"[gate] 出现手机号/绑卡闸门（{gate}），按坑 K3 停手")
    return out


def _phase_b_trial(browser, log=print, open_in_new_tab: bool = True,
                   fresh_session: bool = False) -> str:
    """走 Quick「免费试用」。

    fresh_session=True 时先清空 cookie：绕开「刚建好的 AWS 账号被 AWS 关联到
    计费/绑卡漏斗」（`signup.aws.amazon.com/billing/signup/service?app=Amazon Quick`），
    改为以 Quick 独立注册的身份进工作区。
    """
    if fresh_session and hasattr(browser, "clear_cookies"):
        browser.clear_cookies()
        time.sleep(1)
    old_tab = browser.current_tab() if open_in_new_tab else None
    if open_in_new_tab:
        browser.new_tab(QUICK_TRIAL_URL)
    else:
        browser.goto(QUICK_TRIAL_URL)
    time.sleep(2)
    browser.dismiss_cookie_banner()

    # 关闭 Phase A 留下的注册页，模拟「关掉页面」后再进 Quick
    if old_tab:
        try:
            browser.close_tab(old_tab)
            browser.switch_tab(browser.tabs()[0])
        except Exception:
            pass

    clicked = False
    for _ in range(3):
        if browser.click_text("Try Quick for free", tag="a,button", timeout_sec=8):
            clicked = True
            break
        try:
            if browser.exists('[data-testid="create-account-button"]'):
                browser.click('[data-testid="create-account-button"]', timeout_sec=10)
                clicked = True
                break
        except Exception:
            pass
        browser.goto(QUICK_TRIAL_URL)
        time.sleep(3)
    if not clicked:
        raise SignupError("Quick 落地页没点到「Try Quick for free」", "cta_missing")

    # CTA 会开新标签页；扫所有标签页等 quick.aws.com（同时盯当前页）
    deadline = time.time() + 120
    last_log = 0.0
    while time.time() < deadline:
        hit = browser.wait_tab_url("quick.aws.com", timeout_sec=5)
        if hit:
            return hit
        cur = browser.url()
        if "quick.aws.com" in cur:
            return cur
        if time.time() - last_log > 20:
            last_log = time.time()
            log(f"[phase-b] 等待跳转；tabs="
                f"{[t.get('url', '')[:60] for t in browser.tabs()]}")
        gate = browser.wait_text(PHONE_GATE_NEEDLES, timeout_sec=1)
        if gate:
            raise SignupError(f"Phase B 仍要求手机号/绑卡（{gate}）", "phone_gate")
        time.sleep(3)
    raise SignupError(f"点击后没进入 quick.aws.com（当前 {browser.url()}）",
                      "trial_not_reached")


def _wait_workspace(browser, log=print, timeout_s: int = WORKSPACE_TIMEOUT_S) -> dict:
    deadline = time.time() + timeout_s
    bootstrap_seen = False
    while time.time() < deadline:
        url = browser.url()
        match = ACCOUNT_URL_RE.search(url)
        if match:
            return {"ok": True, "url": url, "account_id": match.group(1)}
        if "quick.aws.com" in url and "/start" in url:
            return {"ok": True, "url": url}
        body = _body_lower(browser)
        if "your account is ready" in body:
            bootstrap_seen = True
            for label in ("Get started", "Continue", "Start free trial",
                          "Access Amazon Quick", "Launch", "Next"):
                try:
                    if browser.click_text(label, tag="button,a", exact=True,
                                          timeout_sec=2):
                        break
                except Exception:
                    continue
        if "existing builder id" in body:
            try:
                browser.click_continue()
            except Exception:
                pass
        if any(n in body for n in PHONE_GATE_NEEDLES):
            raise SignupError("工作区初始化时被要求手机号/绑卡", "phone_gate")
        time.sleep(6)
    if bootstrap_seen:
        return {"ok": True, "url": browser.url(), "bootstrap_pending": True}
    return {"ok": False, "url": browser.url(),
            "text": _body_lower(browser)[:200]}


def _inspect_payment(browser, log=print) -> dict:
    """付款信息页：先看清有哪些选项（AWS 新版注册通常提供「免费计划，无需付款方式」）。"""
    out: dict = {"url": browser.url()}
    try:
        out["text"] = _body_lower(browser)[:600]
        out["buttons"] = browser.js(
            "[...document.querySelectorAll('button,[role=button],a')]"
            ".filter((e) => e.offsetParent !== null)"
            ".map((e) => (e.textContent || '').trim().slice(0, 28)).filter(Boolean).slice(0, 20)")
        out["fields"] = [f["name"] or f["ph"][:20] for f in _mark_inputs(browser)]
        out["radios"] = browser.js(
            "[...document.querySelectorAll('input[type=radio],label')]"
            ".filter((e) => e.offsetParent !== null)"
            ".map((e) => (e.textContent || e.getAttribute('aria-label') || e.value || '')"
            ".trim().slice(0, 40)).filter(Boolean).slice(0, 12)")
    except Exception as exc:  # noqa: BLE001
        log(f"[pay] 转储失败：{exc}")
        return out
    log(f"[pay] url={out['url'][:80]}")
    log(f"[pay] 文本={out['text'][:240]}")
    log(f"[pay] 按钮={out['buttons']}")
    log(f"[pay] 字段={out['fields']} 选项={out['radios']}")
    # 试图选「免费计划 / 无付款方式」
    for pattern in (r"free plan", r"^free$", r"basic support", r"no payment",
                    r"skip", r"continue without", r"not now"):
        if browser.click_button(pattern, tag="button,a,label,input,[role=radio]",
                                timeout_sec=2):
            log(f"[pay] 点了「{pattern}」")
            time.sleep(2)
            out["clicked"] = pattern
            break
    return out


def _wait_quick_provisioning(browser, phone_source=None, log=print,
                             timeout_s: int = 240) -> dict:
    """设完密码后**留在同一个标签页**等 Quick 自己预配完成。

    官方独立注册流程（aws.com/quick）第 7–8 步：设密码 → “Setting up” 预配（<1 分钟）
    → Welcome 页（Download for macOS / Continue on web for now）→ 进入 Quick 工作区。
    这一步**不需要**也不要回营销页点「免费试用」——那个入口会把会话带进 AWS 计费漏斗
    （signup.aws.amazon.com/billing/signup/service?app=Amazon Quick）。
    """
    out: dict = {"provisioning": False, "welcome": False, "url": ""}
    welcome_needles = ("welcome to aws quick", "download for macos", "continue on web",
                       "download for windows", "get started", "let's go")
    deadline = time.time() + timeout_s
    last_log = 0.0
    while time.time() < deadline:
        try:
            url = browser.url()
        except Exception:
            url = ""
        if "quick.aws.com" in url:
            out |= {"provisioning": True, "welcome": True, "url": url}
            return out
        body = _body_lower(browser)
        if "setting up" in body or "正在设置" in body:
            out["provisioning"] = True
        if "continue on web" in body or "download for macos" in body \
                or "download for windows" in body:
            out["welcome"] = True
            for pattern in (r"^continue on web for now$", r"^continue on web$",
                            r"^continue$", r"^get started$", r"^let's go$"):
                if browser.click_button(pattern, timeout_sec=3):
                    log(f"[provision] Welcome 页点了「{pattern}」")
                    break
            time.sleep(3)
            continue
        if "paymentinformation" in url and not out.get("payment_seen"):
            out["payment_seen"] = True
            out["payment"] = _inspect_payment(browser, log=log)
            if not out["payment"].get("clicked"):
                # 没找到「免费计划/无需付款方式」入口 → 这一关必须要卡
                raise SignupError("付款信息页没有免费计划入口（需要绑卡）", "payment_required")
            time.sleep(2)
            continue
        if "signup.aws.com/starter" in url and not out.get("contact_filled"):
            out["contact_filled"] = True
            out["contact"] = _fill_contact_info(browser, phone_source, log=log)
            _maybe_sms_verify(browser, phone_source, log=log)
            continue
        gate = next((n for n in PHONE_GATE_NEEDLES if n in body), None)
        if gate and not out.get("gate_seen"):
            out["gate_seen"] = gate
            log(f"[provision] 页面出现关键词「{gate}」——先记录，继续观察")
        if "billing" in url or "/billing/" in url or "signup.aws.amazon.com/billing" in url:
            out["billing_redirect"] = url
            log(f"[provision] 被送进计费页：{url}")
            raise SignupError("设完密码后被 AWS 送进计费页", "billing_gate")
        if time.time() - last_log > 15:
            last_log = time.time()
            try:
                btns = browser.js(
                    "[...document.querySelectorAll('button,a[role=button]')]"
                    ".filter((e) => e.offsetParent !== null)"
                    ".map((e) => (e.textContent || '').trim().slice(0, 24)).slice(0, 10)")
                fl = browser.js(
                    "[...document.querySelectorAll('input,select')]"
                    ".filter((e) => e.offsetParent !== null)"
                    ".map((e) => (e.type || e.tagName) + ':'"
                    " + (e.name || e.id || e.placeholder || '')).slice(0, 10)")
            except Exception:
                btns, fl = [], []
            log(f"[provision] url={url[:90]} setting_up={out['provisioning']} "
                f"welcome={out['welcome']}")
            log(f"[provision]   body={body[:220]}")
            log(f"[provision]   buttons={btns} fields={fl}")
        time.sleep(3)
    out["url"] = browser.url()
    return out


def _set_select(browser, idx: int, value: str) -> str | None:
    """把 <select data-qf-idx="idx"> 选到 value（按 value 或可见文本前缀匹配）。"""
    return browser.js(
        "(() => { const el = document.querySelector('select[data-qf-idx=\"%d\"]');"
        " if (!el) return null; const want = %s.toUpperCase();"
        " const opt = [...el.options].find((o) => (o.value || '').toUpperCase() === want"
        "   || (o.textContent || '').trim().toUpperCase().startsWith(want));"
        " if (!opt) return null; el.value = opt.value;"
        " el.dispatchEvent(new Event('change', {bubbles: true}));"
        " el.dispatchEvent(new Event('input', {bubbles: true}));"
        " return (opt.textContent || '').trim(); })()" % (idx, js_str(value)))


def _fill_contact_info(browser, phone_source, log=print,
                       address="1600 Amphitheatre Parkway", city="Mountain View",
                       state="CA", postal="94043") -> dict:
    """填 AWS 新开户的「联系人信息」页（signup.aws.com/starter#/contactinformation）。

    实测字段：`address.addressLine1` + `address.phoneNumber`（国家已选 US、区号 +1）；
    点「Enter address manually」后才展开城市/州/邮编。号码按需现买（接码窗口很短）。
    """
    out: dict = {}
    for pattern in (r"^enter address manually$", r"^enter manually$"):
        if browser.click_button(pattern, tag="button,a", timeout_sec=3):
            log("[contact] 切到手动填地址")
            time.sleep(1)
            break

    phone = None
    if phone_source is not None:
        try:
            phone = phone_source.acquire()
            out["phone"] = phone
            log(f"[contact] 已取号 {phone}")
        except Exception as exc:  # noqa: BLE001
            log(f"[contact] 取号失败：{exc}")

    values = [("addressline1", address), ("addressline2", "Apt 1"), ("address1", address),
              ("city", city), ("postal", postal), ("zip", postal),
              ("state", state), ("province", state)]
    phone_digits = phone.lstrip("+").replace(" ", "") if phone else None

    # 这一页是渐进展开的：第一轮只有 addressLine1/phoneNumber，点继续后才出现
    # city/postalCode 等。所以循环「读字段 → 补空 → 提交」，直到离开该页。
    for attempt in range(7):
        fields = _mark_inputs(browser)
        if not fields:
            log("[contact] 页面已切走（无输入框），停止补填")
            break
        log(f"[contact] 第{attempt + 1}轮字段："
            f"{[(f['idx'], f['name'] or f['ph'][:16], (f['val'] or '')[:12]) for f in fields]}")
        for f in fields:
            hint = f"{f['name']} {f['id']} {f['ph']} {f['aria']}".lower()
            sel = f'input[data-qf-idx="{f["idx"]}"]'
            if (f["val"] or "").strip():
                continue
            is_select = f.get("tag") == "select" or f.get("type") == "select"
            if "phone" in hint and phone_digits:
                if browser.set_input(sel, phone_digits):
                    out["phone_filled"] = True
                continue
            for key, val in values:
                if key in hint:
                    if is_select:
                        got = _set_select(browser, f["idx"], val)
                        out[key] = got or f"(select 未命中 {val})"
                    elif browser.set_input(sel, val):
                        out[key] = val
                    break
        if attempt >= 1 and "contactinformation" in browser.url():
            out["state_fix"] = _fix_state_field(browser, log=log)
        browser.dismiss_cookie_banner()
        clicked = browser.click_continue()
        out["submitted"] = clicked
        time.sleep(4)
        url = browser.url()
        log(f"[contact] 第{attempt + 1}轮提交={clicked} url={url[:80]}")
        if "paymentinformation" in url:
            log("[contact] 已到付款页，停止补填")
            break
        if "contactinformation" not in url and "signup.aws.com/starter" not in url:
            break
    out["url_after"] = browser.url()
    out["after_fields"] = [f["name"] or f["ph"][:16] for f in _mark_inputs(browser)]
    return out


def _fix_state_field(browser, state_code: str = "CA", state_name: str = "California",
                     log=print) -> dict:
    """选中「州/省/地区」这个 Cloudscape dialog 型下拉（`button#address.state`）。

    实测有效的步骤（虚拟列表，California 不在初始 DOM 里）：
      点开 #address.state → 在筛选框里输入 California → 点/回车选中 → Escape 关掉下拉。
    已选中就直接返回，绝不重复打开（重复打开会把 Continue 挡住，页面就不推进了）。
    """
    out: dict = {}
    trigger_js = ('(() => { const b = document.querySelector(\'[id="address.state"]\');'
                  " return b ? (b.textContent || '').trim().slice(0, 24) : null; })()")

    def trigger_text():
        try:
            return browser.js(trigger_js)
        except Exception:
            return None

    def picked_ok() -> bool:
        cur = trigger_text()
        return bool(cur and re.search(rf"{state_code}\b|{state_name}", str(cur), re.I))

    if picked_ok():
        out["already"] = trigger_text()
        return out

    for attempt in range(1, 4):
        try:
            if browser.js('!!document.querySelector(\'[id="address.state"]\')'):
                browser.click('[id="address.state"]', timeout_sec=8)
                time.sleep(1.2)
            for ph in ("filter state", "filter", "search"):
                if browser.click(f'input[placeholder*="{ph}" i]', timeout_sec=2):
                    break
            browser.press("Control+a")
            browser.type_text(state_name[:8])
            time.sleep(1.2)
            hit = browser.click_button(rf"^{state_name}$|^{state_code}$",
                                       tag="div[role=option], [role=option], li",
                                       timeout_sec=3)
            if not hit:
                browser.press("ArrowDown")
                time.sleep(0.3)
                browser.press("Enter")
            time.sleep(1.0)
            browser.press("Escape")          # 关掉下拉，别挡着 Continue
            time.sleep(0.8)
            out[f"try{attempt}"] = trigger_text()
            log(f"[state] 第{attempt}次选州 → {out[f'try{attempt}']!r}")
            if picked_ok():
                out["picked"] = out[f"try{attempt}"]
                break
        except Exception as exc:  # noqa: BLE001
            log(f"[state] 第{attempt}次失败：{exc}")
    return out


def _maybe_sms_verify(browser, phone_source, log=print, timeout_s: int = 120) -> bool:
    """联系人提交后若要求短信验证码，就从接码平台取码填进去。"""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        body = _body_lower(browser)
        code_sel = browser.first_visible(
            ['input[placeholder*="code" i]', 'input[name*="code" i]',
             'input[autocomplete="one-time-code"]'])
        needs_sms = code_sel and any(
            n in body for n in ("code we sent", "verification code", "sent to your phone",
                                "check your phone", "text message"))
        if needs_sms and phone_source is not None:
            log("[sms] 页面要短信验证码，开始轮询接码平台")
            code = phone_source.wait_code(timeout=180)
            if not code:
                raise SignupError("接码超时（短信验证码未到）", "sms_timeout")
            browser.set_input(code_sel, code)
            browser.click_continue()
            time.sleep(3)
            return True
        if any(n in body for n in PHONE_GATE_NEEDLES) and not code_sel:
            log(f"[sms] 页面提示可能需要手机号：{body[:160]}")
        time.sleep(3)
    return False


def register(browser, mail, box, *, name: str, password: str,
             password_submit: str = "close", dry_run: bool = False,
             fresh_phase_b: bool = False, phone_source=None, log=print) -> dict:
    """跑一遍注册。返回 dict（status/url/account_id/phone_gate/...）。

    dry_run=True 时只走到「邮箱输入框出现」就停，用于验证云浏览器链路，
    不会创建任何账号。
    """
    started = time.time() - 300  # 验证码可能已经在路上
    result: dict[str, Any] = {"email": getattr(box, "email", None)}

    # PHASE A: Create account（不是免费试用入口）
    browser.goto(SIGNUP_URL, wait_ms=3000)
    browser.dismiss_cookie_banner()
    if dry_run:
        selector = browser.wait_any(EMAIL_SELECTORS, timeout_sec=60)
        result |= {"status": "dry_run", "url": browser.url(),
                   "email_input": bool(selector)}
        return result

    _submit_email(browser, box.email, log=log)
    if not _handle_step_pages(browser, mail, box, name, started, log=log):
        raise SignupError("name/OTP 阶段超时，未见密码页", "steps_stalled")

    # AWS 的建号页分两种形态：
    #   1) profile.aws.amazon.com 上的「设置密码」（只有密码框）
    #   2) signin.aws.amazon.com/platform/.../signup?registrationCode=…
    #      的 get-verified-username 步（用户名 + 密码 + 确认密码）
    if "/signup" in browser.url() and "signin.aws" in browser.url():
        username = re.sub(r"[^a-zA-Z0-9._-]", "", box.email.split("@")[0]) or "quickfarm"
        log(f"[create] 建号页（用户名={username}）")
        result |= _fill_account_creation(browser, username, password, log=log)
        left = _wait_leave_signup(browser, log=log)
        result["signup_url_after"] = left
        if "signin.aws" in left and "/signup" in left:
            _assert_not_blocked(browser)
            result |= {"status": "signup_stuck", "url": left}
            return result
        # ★ 官方流程：留在本页等预配 → Welcome → 进入 Quick（不要回营销页点免费试用）
        prov = _wait_quick_provisioning(browser, phone_source, log=log)
        result |= {"provisioning": prov}
        if prov.get("welcome") and "quick.aws.com" in (prov.get("url") or ""):
            result |= {"status": "registered", "url": prov["url"],
                       "via": "standalone-provisioning"}
            return result
        log("[provision] 本页没等进工作区，回退到营销页免费试用")
    else:
        result |= _fill_password(browser, password, password_submit, log=log)

    if result.get("phone_gate"):
        result |= {"status": "phone_gate", "url": browser.url()}
        return result  # K3：停手，保留会话供人工/短信平台接管

    # PHASE B: 同一云浏览器会话内，已登录态走 Quick 免费试用
    trial_url = _phase_b_trial(browser, log=log, fresh_session=fresh_phase_b)
    log(f"[phase-b] 已到达 {trial_url}")
    ws = _wait_workspace(browser, log=log)
    if not ws.get("ok"):
        raise SignupError(f"没进工作区：{ws.get('text') or ws.get('url')}",
                          "workspace_timeout")
    result |= {"status": "registered", "url": ws.get("url"),
               "account_id": ws.get("account_id"),
               "bootstrap_pending": ws.get("bootstrap_pending", False),
               "elapsed_s": round(time.time() - started - 0, 1)}
    return result