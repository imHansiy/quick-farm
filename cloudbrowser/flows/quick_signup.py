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
            "[...document.querySelectorAll('input')].slice(0, 6)"
            ".map((e) => (e.type || '') + ':' + (e.placeholder || e.name || e.id || ''))"
            ".join(' | ')") or "")
    except Exception:
        return "?"


def _handle_step_pages(browser, mail, box, name: str, after_ts: float,
                       log=print, deadline_s: int = 600) -> bool:
    """name / OTP 两页可能任意顺序出现；返回是否已到密码页。

    每一步都带「填完没推进就重试」的兜底：AWS 的 SPA 偶尔吞掉一次点击。
    """
    name_done = otp_done = False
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
            if not otp_done:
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


def _phase_b_trial(browser, log=print, open_in_new_tab: bool = True) -> str:
    """已登录态下走 Quick「免费试用」，正常情况下不会再要手机号。"""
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

    # CTA 会开新标签页；扫所有标签页等 quick.aws.com
    url = browser.wait_tab_url("quick.aws.com", timeout_sec=90)
    if not url:
        gate = browser.wait_text(PHONE_GATE_NEEDLES, timeout_sec=10)
        if gate:
            raise SignupError(f"Phase B 仍要求手机号/绑卡（{gate}）", "phone_gate")
        raise SignupError(f"点击后没进入 quick.aws.com（当前 {browser.url()}）",
                          "trial_not_reached")
    return url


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


def register(browser, mail, box, *, name: str, password: str,
             password_submit: str = "close", dry_run: bool = False,
             log=print) -> dict:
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
    result |= _fill_password(browser, password, password_submit, log=log)

    if result.get("phone_gate"):
        result |= {"status": "phone_gate", "url": browser.url()}
        return result  # K3：停手，保留会话供人工/短信平台接管

    # PHASE B: 同一云浏览器会话内，已登录态走 Quick 免费试用
    trial_url = _phase_b_trial(browser, log=log)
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