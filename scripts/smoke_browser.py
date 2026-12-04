#!/usr/bin/env python3
"""云浏览器链路冒烟：建会话 → 开页面 → 读 DOM → 截图 → 关会话。

    python3 scripts/smoke_browser.py                 # example.com 基本链路
    python3 scripts/smoke_browser.py --aws           # 再验一次 AWS Quick 落地页 CTA
    python3 scripts/smoke_browser.py --signup-dry    # 走到 AWS 注册页的邮箱框（不建号）

凭据从环境变量或仓库根 .env / bot.env 读（KERNEL_BASE_URL / KERNEL_API_KEY）。
不打印任何 key；会话一定显式删除（KERNEL 会话另有 idle 超时兜底）。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cloudbrowser import CloudBrowser  # noqa: E402
from cloudbrowser.kernel_client import load_env_into_environ  # noqa: E402
from cloudbrowser.flows import quick_signup  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--aws", action="store_true", help="额外验证 AWS Quick 落地页")
    ap.add_argument("--signup-dry", action="store_true",
                    help="走到 AWS builderId 注册页邮箱框就停（不创建账号）")
    ap.add_argument("--headful", action="store_true")
    ap.add_argument("--proxy", default=os.environ.get("QUICK_BOT_KERNEL_PROXY", ""))
    args = ap.parse_args()

    loaded = load_env_into_environ()
    print(f"[env] loaded: {loaded}")

    with CloudBrowser(name="qf-smoke", stealth=True, headless=not args.headful,
                      timeout_seconds=900, proxy=args.proxy or None) as browser:
        browser.goto("https://example.com")
        print("[base] url =", browser.url())
        print("[base] title =", browser.title())
        print("[base] text =", browser.text().strip()[:120])
        print("[base] js(1+1) =", browser.js("1+1"))
        shot = browser.screenshot(ROOT / "debug" / "smoke-example.png")
        print("[base] screenshot =", shot)

        if args.aws:
            browser.goto(quick_signup.QUICK_TRIAL_URL, wait_ms=4000)
            browser.dismiss_cookie_banner()
            print("[aws] url =", browser.url())
            print("[aws] cta data-testid =",
                  browser.exists('[data-testid="create-account-button"]'))
            print("[aws] text has 'Try Quick' =",
                  "Try Quick" in browser.text())
            print("[aws] screenshot =",
                  browser.screenshot(ROOT / "debug" / "smoke-quick-landing.png"))

        if args.signup_dry:
            # dry-run 不需要邮箱对象：直接跑流程前半段，验证能到邮箱框
            browser.goto(quick_signup.SIGNUP_URL, wait_ms=4000)
            browser.dismiss_cookie_banner()
            selector = browser.wait_any(quick_signup.EMAIL_SELECTORS, timeout_sec=60)
            print("[signup] email input =", selector)
            print("[signup] url =", browser.url())
            print("[signup] screenshot =",
                  browser.screenshot(ROOT / "debug" / "smoke-signup.png"))
            print("[signup] result =", {"email_input": bool(selector)})
    print("[done] session closed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
