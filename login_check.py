#!/usr/bin/env python3
"""账号存活复验（云浏览器版）：用已注册的邮箱+密码登一次 Quick。

    python3 login_check.py user@example.com [--env-file .env]

判定口径：登录后 URL 命中 `quick.aws.com` 视为可用；出现手机号/绑卡闸门记
`phone_gate`；出现 ERR-837 / 密码错误等按原文回报。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from cloudbrowser import CloudBrowser, CloudBrowserError  # noqa: E402
from cloudbrowser.flows import quick_signup as qs  # noqa: E402
from cloudbrowser.kernel_client import KernelClient, load_env_into_environ  # noqa: E402

ACCOUNTS_FILE = BASE / "accounts.json"


def load_account(email: str) -> dict:
    if not ACCOUNTS_FILE.exists():
        return {}
    try:
        return (json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8")) or {}).get(email, {})
    except ValueError:
        return {}


def check(email: str, password: str, *, env_file: str | None = None,
          password_submit: str = "close") -> dict:
    load_env_into_environ(env_file)
    result: dict = {"email": email}
    with CloudBrowser(client=KernelClient.from_env(),
                      name=f"qf-login-{email.split('@')[0][:20]}",
                      stealth=True, timeout_seconds=900,
                      debug_dir=BASE / "debug") as browser:
        browser.goto("https://aws.amazon.com/quick/", wait_ms=3000)
        browser.dismiss_cookie_banner()
        if not browser.click_button(r"^sign in$", timeout_sec=10):
            browser.goto("https://quick.aws.com/", wait_ms=3000)
        time.sleep(2)
        email_sel = browser.wait_any(qs.EMAIL_SELECTORS, timeout_sec=45)
        if not email_sel:
            result |= {"status": "no_email_input", "url": browser.url()}
            return result
        browser.set_input(email_sel, email)
        browser.click_continue()
        time.sleep(3)
        pw_sel = browser.wait_any(qs.PASSWORD_SELECTORS, timeout_sec=60)
        if not pw_sel:
            result |= {"status": "no_password_page", "url": browser.url()}
            return result
        browser.set_input(pw_sel, password)
        browser.click_continue()
        time.sleep(4)
        otp_sel = browser.wait_any(qs.OTP_SELECTORS, timeout_sec=30)
        if otp_sel:
            from mailpool import Mailbox, get_provider
            mail = get_provider("outlook-direct")
            code = mail.wait_code(Mailbox(email=email, kind=mail.name),
                                  after_ts=time.time() - 300, timeout=180)
            if code:
                browser.set_input(otp_sel, code)
                browser.click_continue()
                time.sleep(5)
        url = browser.url()
        body = browser.text().lower()
        if "quick.aws.com" in url:
            result |= {"status": "alive", "url": url}
        elif any(n in body for n in qs.PHONE_GATE_NEEDLES):
            result |= {"status": "phone_gate", "url": url}
        else:
            result |= {"status": "unknown", "url": url, "text": body[:200]}
        shot = browser.screenshot(BASE / "debug" / f"login-{email.replace('@', '_at_')}.png")
        if shot:
            result["screenshot"] = shot
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="AWS Quick 账号存活复验（云浏览器）")
    ap.add_argument("email")
    ap.add_argument("--password", default=None, help="缺省从 accounts.json 取")
    ap.add_argument("--password-submit", default="close")
    ap.add_argument("--env-file", default=None)
    args = ap.parse_args()
    rec = load_account(args.email)
    password = args.password or rec.get("password")
    if not password:
        print(f"找不到 {args.email} 的密码（accounts.json 里没有，也没给 --password）")
        return 2
    try:
        result = check(args.email, password, env_file=args.env_file,
                       password_submit=args.password_submit)
    except CloudBrowserError as exc:
        print(f"[fail] 云浏览器：{exc}")
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result.get("status") == "alive" else 1


if __name__ == "__main__":
    sys.exit(main())
