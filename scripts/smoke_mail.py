#!/usr/bin/env python3
"""mailpool 只读冒烟脚本：确认两条邮箱通道能不能用。

    python3 scripts/smoke_mail.py --provider cftemp
    python3 scripts/smoke_mail.py --provider outlook
    python3 scripts/smoke_mail.py --provider cftemp --create      # 建一个地址并随即删除
    python3 scripts/smoke_mail.py --provider all --env-file /path/to/.env

设计成**只读**：
  * outlook 侧只读账号表与项目计数，绝不 claim（不占用池里的号）；
  * cftemp 侧只做鉴权 + 列地址，只有显式 `--create` 才会建一个临时地址并立即删掉。

输出里不会出现任何密钥：凭据只打「已配置 / 未配置」和打码值。
凭据来源：进程环境变量；`--env-file` 可以额外把一个 .env 灌进环境（进程变量优先）。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# 允许直接 `python3 scripts/smoke_mail.py` 运行
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mailpool import MailProviderError, get_provider  # noqa: E402
from mailpool.base import mask  # noqa: E402


def load_env_file(path: str | None) -> str | None:
    """把一个 .env 灌进 os.environ（已存在的进程变量优先）。只读，不回显内容。"""
    candidate = path or os.environ.get("MAIL_ENV_FILE")
    if not candidate:
        return None
    env_path = Path(candidate).expanduser()
    if not env_path.is_file():
        print(f"[warn] env 文件不存在：{env_path}")
        return None
    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value
    return str(env_path)


def mask_email(email: str | None) -> str:
    """邮箱本地部分打码，避免冒烟输出里满是真实账号。"""
    text = str(email or "")
    if "@" not in text:
        return text or "(空)"
    local, _, domain = text.partition("@")
    return f"{local[:2]}{'*' * max(1, len(local) - 2)}@{domain}"


def report(label: str, value) -> None:
    print(f"  {label:<12}: {value}")


def smoke_cftemp(args) -> bool:
    print("\n== cftemp（自托管 cloudflare_temp_email）==")
    try:
        provider = get_provider("cftemp")
    except MailProviderError as exc:
        print(f"  ✗ 构建 provider 失败：{exc}")
        return False

    base = provider.base_url or "(未配置)"
    print(f"  base        : {base}")
    report("admin_auth", "已配置 " + mask(provider.admin_auth) if provider.admin_auth
           else "未配置（可用 CFTEMP_JWT 只读）")
    report("site_password", "已配置" if provider.site_password else "未配置")
    report("jwt", "已配置 " + mask(provider.jwt) if provider.jwt else "未配置")

    health = provider.health()
    if health.get("ok"):
        report("health", f"✓ HTTP {health.get('status')} mode={health.get('mode')}"
                         + (f" 地址数={health.get('address_count')}"
                            if health.get("address_count") is not None else ""))
    else:
        report("health", f"✗ status={health.get('status')} error={health.get('error')}")
        if health.get("hint"):
            report("hint", health["hint"])

    stats = provider.stats()
    report("stats", f"ok={stats.get('ok')} mode={stats.get('mode')} "
                    f"address_count={stats.get('address_count')}"
                    + (f" error={stats.get('error')}" if stats.get("error") else ""))

    if stats.get("ok") and provider.admin_auth:
        try:
            listing = provider.list_addresses(limit=3)
            report("最近地址", ", ".join(mask_email(item.get("name"))
                                        for item in listing.get("results") or []) or "(无)")
            report("地址总数", listing.get("count"))
        except MailProviderError as exc:
            report("列地址", f"✗ {exc}")
            return False

    if args.create:
        print("  --create: 建一个临时地址（用完立刻删除）")
        try:
            box = provider.acquire()
            report("新地址", box.email)
            report("address_id", box.id)
            provider.release(box, ok=False, detail="smoke 用完即删")
            if provider.last_error:
                report("删除", f"✗ {provider.last_error}")
                return False
            report("删除", "✓ 已删除")
        except MailProviderError as exc:
            report("创建/删除", f"✗ {exc}")
            return False
    else:
        print("  （只读模式：没有 --create 就不建地址）")

    return bool(health.get("ok") and stats.get("ok"))


def smoke_outlook(args) -> bool:
    print("\n== outlook（邮箱池 /api/external/*）==")
    try:
        provider = get_provider("outlook")
    except MailProviderError as exc:
        print(f"  ✗ 构建 provider 失败：{exc}")
        return False

    report("base", provider.base_url)
    report("api_key", "已配置 " + mask(provider.api_key) if provider.api_key
           else "未配置（需要 OEP_EXTERNAL_API_KEY / OUTLOOK_API_KEY）")
    report("project_key", provider.project_key)
    report("allow_claim", provider.allow_claim)
    report("user_agent", (provider.user_agent or "")[:56] + "…")

    health = provider.health()
    if health.get("ok"):
        report("health", f"✓ HTTP {health.get('status')} 账号数={health.get('account_count')}")
    else:
        report("health", f"✗ status={health.get('status')} error={health.get('error')}")
        if health.get("hint"):
            report("hint", health["hint"])

    stats = provider.stats()
    report("stats", f"ok={stats.get('ok')} account_count={stats.get('account_count')} "
                    f"project_count={stats.get('project_count')}"
                    + (f" error={stats.get('error')}" if stats.get("error") else ""))

    if stats.get("ok"):
        sample = stats.get("accounts_sample") or []
        shown = [email if args.show_emails else mask_email(email) for email in sample[:5]]
        report("账号样例", ", ".join(shown) or "(池里还没有账号)")
        project = stats.get("project")
        if project:
            report("本项目", f"{project.get('project_key')} total={project.get('total')} "
                             f"available={project.get('available')} claimed={project.get('claimed')} "
                             f"success={project.get('success')} failed={project.get('failed')}")
        else:
            report("本项目", f"项目 {provider.project_key} 还没建（首次 claim 会自动 start）")
    print("  （冒烟不 claim：不占用池里的号，也不改动任何状态）")
    return bool(health.get("ok") and stats.get("ok"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="mailpool 只读冒烟")
    parser.add_argument("--provider", default="cftemp",
                        choices=["cftemp", "outlook", "outlook-direct", "all"],
                        help="要冒烟的通道；all = 两个都跑")
    parser.add_argument("--create", action="store_true",
                        help="cftemp：额外建一个地址并立刻删除（默认只读）")
    parser.add_argument("--env-file", default=None,
                        help="额外加载的 .env（进程已有的环境变量优先）")
    parser.add_argument("--show-emails", action="store_true",
                        help="outlook：账号样例不打码（默认打码）")
    args = parser.parse_args(argv)

    loaded = load_env_file(args.env_file)
    print(f"env 文件    : {loaded or '(未加载；只用进程环境变量)'}")
    print(f"MAIL_PROVIDER: {os.environ.get('MAIL_PROVIDER') or '(未设置，默认 cftemp)'}")

    results = []
    if args.provider in ("cftemp", "all"):
        results.append(smoke_cftemp(args))
    if args.provider in ("outlook", "all"):
        results.append(smoke_outlook(args))
    if args.provider == "outlook-direct":
        print("\n== outlook-direct ==（只读指定邮箱，需 OUTLOOK_DIRECT_EMAIL）")
        try:
            provider = get_provider("outlook-direct")
            print(f"  指定邮箱 : {provider.email or '(未配置 OUTLOOK_DIRECT_EMAIL)'}")
            health = provider.health()
            report("health", f"ok={health.get('ok')} status={health.get('status')} "
                             f"error={health.get('error')}")
            results.append(bool(health.get("ok")))
        except MailProviderError as exc:
            print(f"  ✗ {exc}")
            results.append(False)

    ok = all(results) if results else False
    print(f"\n结果        : {'✓ 全部通过' if ok else '✗ 有失败项（看上面每行的 error/hint）'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
