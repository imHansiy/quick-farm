"""通道注册表：按名字（或 MAIL_PROVIDER）构造 provider。

    get_provider()                 # 读 MAIL_PROVIDER，缺省 cftemp
    get_provider("outlook")        # 显式指定
    get_provider("outlook", project_key="aws-quick")
    providers()                    # {'cftemp': CFTempProvider, 'outlook': ..., 'outlook-direct': ...}
"""

from __future__ import annotations

from . import _http
from .base import MailProvider, MailProviderError
from .cftemp import CFTempProvider
from .outlook import OutlookDirectProvider, OutlookPoolProvider

DEFAULT_PROVIDER = "cftemp"

_PROVIDERS: dict[str, type[MailProvider]] = {
    CFTempProvider.name: CFTempProvider,
    OutlookPoolProvider.name: OutlookPoolProvider,
    OutlookDirectProvider.name: OutlookDirectProvider,
}


def providers() -> dict[str, type[MailProvider]]:
    """所有已注册通道（名字 → 类）。"""
    return dict(_PROVIDERS)


def resolve_name(name: str | None = None) -> str:
    """解析通道名：显式参数 > MAIL_PROVIDER > 默认 cftemp。"""
    explicit = str(name or "").strip()
    if explicit:
        return explicit.lower()
    from_env = _http.env("MAIL_PROVIDER", None)
    if from_env:
        return str(from_env).strip().lower()
    return DEFAULT_PROVIDER


def get_provider(name: str | None = None, **kwargs) -> MailProvider:
    """构造一个 provider。多余的关键字参数透传给通道自己的 `from_env()`。"""
    resolved = resolve_name(name)
    if resolved not in _PROVIDERS:
        raise MailProviderError(
            f"未知的邮箱通道 {resolved!r}；可选：{', '.join(sorted(_PROVIDERS))}"
            f"（也可以用环境变量 MAIL_PROVIDER 指定）"
        )
    return _PROVIDERS[resolved].from_env(**kwargs)
