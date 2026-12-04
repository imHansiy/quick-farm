"""mailpool —— AWS Quick 注册机的邮箱层（纯标准库）。

两条通道，一套接口：

    from mailpool import get_provider

    mail = get_provider()                 # 读 MAIL_PROVIDER，缺省 cftemp
    mail = get_provider("outlook")        # Outlook 邮箱池（项目池 claim 流程）
    mail = get_provider("outlook-direct") # 指定一个已在池里的地址，只读验证码

    box = mail.acquire()                  # cftemp 建新址 / outlook 从池里领号
    code = mail.wait_code(box, timeout=180, subject_hint="verify")
    mail.release(box, ok=bool(code), detail="注册成功")

约定：
  * 凭据只从环境变量读，绝不硬编码、绝不打印；缺什么变量会在错误消息里点名。
  * 抽出来的验证码是 6 位数字（AWS Quick 的格式），见 `codes.py`。
  * 取到邮箱后会走 `domain_policy.assert_usable_domain()`：公共临时邮箱域名会被
    AWS Quick 以 ERR-837 拒绝，本地先拦掉。
"""

from __future__ import annotations

from .base import (
    ERR_837_HINT,
    Mailbox,
    MailDomainRejected,
    MailPoolEmpty,
    MailProvider,
    MailProviderError,
)
from .cftemp import CFTempProvider
from .codes import extract_code, extract_code_from_mail, is_newer_than, parse_timestamp
from .domain_policy import (
    PUBLIC_TEMP_DOMAINS,
    assert_usable_domain,
    domain_of,
    is_public_temp_domain,
)
from .outlook import OutlookDirectProvider, OutlookPoolProvider
from .registry import DEFAULT_PROVIDER, get_provider, providers

__all__ = [
    # 冻结接口
    "get_provider",
    "providers",
    "Mailbox",
    "MailProvider",
    "MailProviderError",
    "MailDomainRejected",
    "MailPoolEmpty",
    # provider 实现
    "CFTempProvider",
    "OutlookPoolProvider",
    "OutlookDirectProvider",
    "DEFAULT_PROVIDER",
    # 域名策略
    "PUBLIC_TEMP_DOMAINS",
    "assert_usable_domain",
    "is_public_temp_domain",
    "domain_of",
    "ERR_837_HINT",
    # 抽码
    "extract_code",
    "extract_code_from_mail",
    "is_newer_than",
    "parse_timestamp",
]
