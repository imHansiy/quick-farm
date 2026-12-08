#!/usr/bin/env python3
"""接码号码源：AWS 开户的「联系人信息」页需要真实可收码的手机号。

实现按需取号（走到联系方式页才买），因为接码平台的激活窗口很短。

号码源来自 workspace 的 `sms-platform` skill（HeroSMS / SMSPool / 5SIM 统一接口）：
    <repo-root>/.dsh/skills/sms-platform/scripts
路径可用 `SMS_SKILL_SCRIPTS` 覆盖；凭据仍由那个 skill 从项目 .env 读。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

DEFAULT_SKILL = Path("/home/ubuntu/projects/re-workspace/.dsh/skills/sms-platform/scripts")


def _load_sms_module():
    scripts = Path(os.environ.get("SMS_SKILL_SCRIPTS") or DEFAULT_SKILL)
    if not (scripts / "sms_platform.py").is_file():
        raise RuntimeError(
            f"找不到 sms-platform skill（{scripts}/sms_platform.py）。"
            "设 SMS_SKILL_SCRIPTS 指向它的 scripts 目录，或改用 --phone none。")
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import sms_platform  # type: ignore
    return sms_platform


class HeroSmsPhone:
    """HeroSMS 号源：`service='am'`（Amazon）、默认美国（country=187）。"""

    name = "herosms"

    def __init__(self, provider: str = "hero-sms", service: str = "am",
                 country: int = 187, max_price: float = 0.15, log=print) -> None:
        self.provider = provider
        self.service = service
        self.country = country
        self.max_price = max_price
        self.log = log
        self.activation = None
        self.phone = None

    def __enter__(self) -> "HeroSmsPhone":
        return self

    def __exit__(self, *exc) -> None:
        self.release(ok=False)

    def acquire(self) -> str:
        sms_platform = _load_sms_module()
        sms = sms_platform.get_provider(self.provider)
        self.log(f"[phone] {self.provider} 买号 service={self.service} "
                 f"country={self.country} max_price={self.max_price}")
        act = sms.buy(self.service, country=self.country, max_price=self.max_price)
        self.activation = act
        self.phone = act.phone
        self.log(f"[phone] 号码 {act.phone}（id={act.id} cost={act.cost} {act.currency}）")
        return act.phone

    def wait_code(self, timeout: int = 180):
        if self.activation is None:
            return None
        sms_platform = _load_sms_module()
        sms = sms_platform.get_provider(self.provider)
        try:
            code, act = sms.wait_for_code(self.activation.id, timeout=timeout)
            self.log(f"[phone] 收到验证码 {code}")
            return code
        except Exception as exc:  # noqa: BLE001
            self.log(f"[phone] 取码失败：{exc}")
            return None

    def release(self, ok: bool = False) -> None:
        if self.activation is None:
            return
        try:
            sms_platform = _load_sms_module()
            sms = sms_platform.get_provider(self.provider)
            if ok:
                sms.finish(self.activation.id, wait=True)
                self.log("[phone] 激活完成（finish）")
            else:
                sms.cancel(self.activation.id, wait=True)
                self.log("[phone] 已取消激活（cancel）")
        except Exception as exc:  # noqa: BLE001
            self.log(f"[phone] 收尾失败（{exc}），号码可能在 ~2 分钟宽限期后自动释放")
        finally:
            self.activation = None


def get_phone_source(name: str | None, log=print):
    """按名字构造号码源；`none`/空 返回 None（联系方式页会跳过手机号）。"""
    if not name or name in ("none", "off"):
        return None
    if name in ("herosms", "hero-sms", "hero"):
        return HeroSmsPhone(log=log)
    raise SystemExit(f"未知号码源 {name!r}（可选：none / herosms）")
