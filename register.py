#!/usr/bin/env python3
"""quick-farm 注册入口（云浏览器版）。

与上游的区别：
  * 浏览器：本地 Playwright/Chromium → **KERNEL 云浏览器**（`cloudbrowser/`），
    本机不再下载或启动任何浏览器；
  * 邮箱：outlook_mail 单通道 → `mailpool/` 多通道（CF 临时邮箱 / Outlook 池），
    并在取号前用域名策略拦掉 AWS 必拒的公共临时邮箱域名（ERR-837）；
  * 流程：把已知坑写进 `cloudbrowser/flows/quick_signup.py`（先建 Builder ID、
    填完密码就离开、再走 Quick 免费试用；弹手机号则停手记录）。

用法::

    python3 register.py --provider cftemp            # 自动取一个 CF 临时邮箱
    python3 register.py --provider outlook           # 从 Outlook 池 claim 一个
    python3 register.py user@example.com --dry-run   # 只验证链路到邮箱框
    python3 register.py --provider cftemp --keep-open  # 保留云浏览器会话（人工接管）

结果写入 accounts.json（600）；不会打印任何密码以外的凭据（密码本身只落盘）。
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import string
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from cloudbrowser import CloudBrowser, CloudBrowserError  # noqa: E402
from cloudbrowser.local_driver import LocalBrowser  # noqa: E402
from phone import get_phone_source  # noqa: E402
from cloudbrowser.flows import quick_signup  # noqa: E402
from cloudbrowser.kernel_client import (KernelClient, env as kenv,  # noqa: E402
                                        load_env_into_environ)

ACCOUNTS_FILE = BASE / "accounts.json"
FIRST = ["Alex", "Sam", "Chris", "Jamie", "Taylor", "Jordan", "Casey", "Robin",
         "Avery", "Quinn", "Skyler", "Riley", "Morgan", "Drew", "Kai", "Noa"]
LAST = ["Lee", "Kim", "Park", "Chen", "Wang", "Lin", "Liu", "Zhang", "Yang",
        "Wu", "Zhou", "Xu", "Sun", "Hu", "Zhu", "Gao"]


# ---------------------------------------------------------------- 账号落盘


def load_accounts() -> dict:
    if ACCOUNTS_FILE.exists():
        try:
            return json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
        except ValueError:
            return {}
    return {}


def save_account(key: str, rec: dict) -> None:
    data = load_accounts()
    data[key] = rec
    fd = os.open(ACCOUNTS_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, ensure_ascii=False)
    os.chmod(ACCOUNTS_FILE, 0o600)


def gen_password() -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(18))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw) and any(c in "!@#$%^&*" for c in pw)):
            return pw


def gen_name() -> str:
    """坑 K4：账号名不要乱填（乱填/重复名字会抬风控），用常见英文名组合。"""
    return f"{secrets.choice(FIRST)} {secrets.choice(LAST)}"


# ---------------------------------------------------------------- 主流程


def run_one(target: str | None, args: argparse.Namespace) -> int:
    log = print
    loaded = load_env_into_environ(args.env_file or kenv("QUICKFARM_ENV_FILE"))
    if loaded:
        log(f"[env] {loaded}")
    if args.proxy:
        os.environ["QUICK_BOT_KERNEL_PROXY"] = args.proxy

    # --- 邮箱：先取号（坑 K1 的域名策略在 provider 内部执行）
    try:
        from mailpool import Mailbox, get_provider
        from mailpool import domain_policy as dp
    except Exception as exc:  # mailpool 未就绪时给出明确指引
        raise SystemExit(f"mailpool 不可用（{exc}）：请确认仓库包含 mailpool/ 目录")

    explicit = bool(target and "@" in target)
    provider_name = args.provider or ("outlook-direct" if explicit else None)
    mail = get_provider(provider_name)
    box = None
    if explicit:
        # 指定地址：不领号，只读它（outlook 池里已有的号 / 自建转发地址）
        box = Mailbox(email=target, kind=mail.name)
        dp.assert_usable_domain(box.email)
    elif not args.dry_run:
        if args.domain and mail.name == "cftemp":
            box = mail.acquire(domain=args.domain)
        else:
            box = mail.acquire()
        dp.assert_usable_domain(box.email)
    log(f"[mail] provider={mail.name} box={box.email if box else '-'}")
    if mail.name == "outlook":
        log("[warn] Outlook 池的 /api/external/emails 只给 255 字符 body_preview，"
            "AWS 的验证码在正文靠后位置 → 会稳定 otp_timeout。"
            "详见 docs/OUTLOOK-PREVIEW-LIMIT.md；建议改用 --provider cftemp。")

    name = args.name or gen_name()
    password = gen_password()
    email_key = box.email if box else (target or "dry-run")
    prev = load_accounts().get(email_key) or {}
    if prev.get("password"):
        # 坑 K4：半途失败的号必须复用原密码，否则 Builder ID 登录态对不上
        password = prev["password"]
        log("[start] 复用已保存密码（续跑）")

    rec = {"email": email_key, "name": name, "password": password,
           "provider": args.provider or ("explicit" if target else "cftemp"),
           "status": "started", "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
           "browser": "kernel-cloud"}
    if not args.dry_run:
        save_account(email_key, rec)
    log(f"[start] {email_key} name={name} dry_run={args.dry_run}")

    session_name = f"qf-{email_key.split('@')[0][:24]}-{secrets.token_hex(2)}"
    if args.backend == "local":
        # 本地 Chromium：可以直连裸代理 URL（KERNEL 只接受它自己注册的代理资源）
        browser = LocalBrowser(
            name=session_name,
            headless=not args.headful,
            timeout_seconds=args.session_timeout,
            proxy=(args.proxy or None),
            debug_dir=BASE / "debug",
            log=log,
        )
        rec["browser"] = "local-chromium"
    else:
        browser = CloudBrowser(
            client=KernelClient.from_env(),
            name=session_name,
            stealth=True,
            headless=args.headless,
            timeout_seconds=args.session_timeout,
            proxy=(os.environ.get("QUICK_BOT_KERNEL_PROXY") or None),
            tags={"task": "aws-quick-signup", "provider": rec["provider"]},
            debug_dir=BASE / "debug",
            log=log,
        )
    phone_src = get_phone_source(args.phone, log=log)
    rc = 1
    try:
        browser.start()
        if kenv("QUICKFARM_CHAT_NOTE"):
            log(f"[note] {kenv('QUICKFARM_CHAT_NOTE')}")
        result = quick_signup.register(
            browser, mail, box, name=name, password=password,
            password_submit=args.password_submit, dry_run=args.dry_run,
            fresh_phase_b=args.fresh_phase_b, phone_source=phone_src, log=log)
        rec |= result
        rec["session_id"] = browser.session_id
        rec["status"] = result.get("status", "unknown")
        shot = browser.screenshot(BASE / "debug" / f"{email_key.replace('@', '_at_')}-final.png")
        if shot:
            rec["screenshot"] = shot
        log(f"[result] {json.dumps({k: v for k, v in result.items() if k != 'password'}, ensure_ascii=False)}")
        if rec["status"] in ("registered", "dry_run"):
            rc = 0
    except quick_signup.SignupError as exc:
        rec |= {"status": f"failed:{exc.reason}", "error": str(exc)[:400]}
        log(f"[fail] {exc}")
        try:
            browser.screenshot(BASE / "debug" / f"{email_key.replace('@', '_at_')}-fail.png")
        except Exception:
            pass
    except CloudBrowserError as exc:
        rec |= {"status": "failed:browser", "error": str(exc)[:400]}
        log(f"[fail] 云浏览器：{exc}")
    except Exception as exc:  # noqa: BLE001
        import traceback
        rec |= {"status": "failed:unknown", "error": f"{type(exc).__name__}: {exc}"[:400]}
        log(f"[fail] {type(exc).__name__}: {exc}")
        log(traceback.format_exc()[-1200:])
    finally:
        if args.keep_open and browser.session_id:
            rec["session_kept"] = browser.session_id
            log(f"[keep-open] 云浏览器会话保留：{browser.session_id}"
                f"（手工接手后请自行删除）")
        else:
            browser.close()
        if not args.dry_run:
            save_account(email_key, rec)
        if phone_src is not None:
            phone_src.release(ok=rec.get("status") == "registered")
        if mail is not None and box is not None:
            try:
                mail.release(box, ok=rec.get("status") == "registered",
                             detail=str(rec.get("error", ""))[:200])
            except Exception as exc:
                log(f"[mail] release 失败：{exc}")
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description="AWS Quick 注册（云浏览器 + 邮箱池）")
    ap.add_argument("target", nargs="?",
                    help="可选：指定邮箱地址或用 provider 自动取号（省略即自动取号）")
    ap.add_argument("--provider", choices=["cftemp", "outlook", "outlook-direct"],
                    default=kenv("QUICKFARM_MAIL_PROVIDER"),
                    help="邮箱通道；缺省读 QUICKFARM_MAIL_PROVIDER / MAIL_PROVIDER")
    ap.add_argument("--name", default=None, help="注册用的姓名（缺省随机常见英文名）")
    ap.add_argument("--domain", default=None,
                    help="CF 临时邮箱域名（cftemp 通道；缺省由服务端轮换）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只验证云浏览器链路到注册页邮箱框，不创建账号")
    ap.add_argument("--password-submit", choices=["close", "continue"],
                    default=kenv("QUICKFARM_PASSWORD_SUBMIT") or "close",
                    help="填完密码后的动作：close=直接离开（坑 K2 推荐）；"
                         "continue=提交并观察是否弹手机号")
    ap.add_argument("--backend", choices=["kernel", "local"], default="kernel",
                    help="kernel=KERNEL 云浏览器（默认）；local=本地 Chromium，"
                         "可直连裸代理 URL")
    ap.add_argument("--headless", action="store_true",
                    help="无头会话（kernel 默认人头便于取证；local 默认无头）")
    ap.add_argument("--headful", action="store_true",
                    help="local 后端下带头显示（需要 X/wayland）")
    ap.add_argument("--session-timeout", type=int,
                    default=int(kenv("QUICKFARM_SESSION_TIMEOUT") or 1800),
                    help="云浏览器 idle 超时（秒）")
    ap.add_argument("--proxy", default=kenv("QUICK_BOT_KERNEL_PROXY"),
                    help="KERNEL 代理引用：default/direct 或 {\"name\": \"<代理名>\"}")
    ap.add_argument("--phone", default=os.environ.get("QUICKFARM_PHONE_PROVIDER") or "none",
                    choices=["none", "herosms"],
                    help="接码号码源：AWS 联系方式页用；none=不填手机号")
    ap.add_argument("--fresh-phase-b", action="store_true",
                    help="Phase B 前清空 cookie：绕开 AWS 计费/绑卡漏斗，走 Quick 独立注册")
    ap.add_argument("--keep-open", action="store_true",
                    help="流程结束后保留云浏览器会话（人工接管/排查）")
    ap.add_argument("--env-file", default=None, help="显式指定 .env/bot.env")
    args = ap.parse_args()

    if args.target and "@" not in args.target:
        # 允许传本地部分，用 provider 的池匹配（保持与上游 CLI 兼容）
        args.name = args.name or None
    return run_one(args.target, args)


if __name__ == "__main__":
    sys.exit(main())
