"""邮箱层公共契约：Mailbox 数据类 + MailProvider 抽象基类 + 异常体系。

本模块只有标准库依赖，是 `mailpool` 里其他模块的地基：
  * `Mailbox` 描述一个可用邮箱（地址、通道、通道内的标识与凭证）；
  * `MailProvider` 是各通道统一的五个动作（取号 / 等码 / 回报 / 统计 / 体检）；
  * 异常体系把「凭据缺失 / 池空 / 域名不可用」区分开，便于注册机分流处理。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

# AWS Quick 对公共临时邮箱域名返回 ERR-837，下面的提示会在域名被拒时随异常一起抛出。
ERR_837_HINT = (
    "AWS Quick 会拒绝公共临时邮箱域名（错误码 ERR-837），"
    "必须使用自有域名（例如自托管 cloudflare_temp_email 绑定的域名）"
)


def mask(secret: str | None, keep: int = 4) -> str:
    """打码显示密钥/令牌，任何日志与异常里都不允许出现明文。"""
    if not secret:
        return "(未配置)"
    text = str(secret)
    if len(text) <= keep * 2:
        return "***"
    return f"{text[:keep]}…{text[-keep:]}"


@dataclass
class Mailbox:
    """一个已就绪的收件箱。

    字段含义：
      email  邮箱地址（对外唯一可用的身份）
      kind   来源通道：`cftemp` / `outlook` / `outlook-direct`
      id     通道内标识：cftemp 是 address_id，outlook 是 account_id
      token  读信凭证：cftemp 是地址 JWT，outlook 是 claim_token
      meta   通道私有附加信息（project_key、租约到期时间、请求名前缀等）
    """

    email: str
    kind: str
    id: str | None = None
    token: str | None = None
    meta: dict = field(default_factory=dict)

    def __repr__(self) -> str:  # 避免 token 意外进日志
        return (f"Mailbox(email={self.email!r}, kind={self.kind!r}, id={self.id!r}, "
                f"token={mask(self.token)!r}, meta_keys={sorted(self.meta)})")

    __str__ = __repr__


class MailProviderError(RuntimeError):
    """邮箱层通用错误：缺凭据、上游报错、返回体不符合预期等。"""


class MailDomainRejected(MailProviderError):
    """域名不可用（公共临时邮箱等）。

    消息里必定带 AWS ERR-837 提示，调用方可以直接把消息透给用户。
    """


class MailPoolEmpty(MailProviderError):
    """项目池里没有可领取的邮箱。

    注意：上游用 HTTP 200 + `success:false` 表达这种情况，**不是故障**，
    通常代表这一批号已经领完，稍后重试或换项目即可。
    """


class MailProvider(ABC):
    """所有邮箱通道的统一接口。

    子类必须实现 `acquire` 与 `wait_code`；`release` / `stats` / `health`
    有保守的默认实现，但两条真实通道都会覆盖它们。
    """

    name: str = "base"

    @abstractmethod
    def acquire(self) -> Mailbox:
        """取一个可用邮箱：cftemp 新建地址，outlook 从项目池领取。"""

    @abstractmethod
    def wait_code(self, box: Mailbox, after_ts: float | None = None,
                  timeout: int = 180, subject_hint: str | None = None) -> str | None:
        """等验证码：轮询收件箱，命中返回 6 位数字，超时返回 None。

        after_ts 是 Unix 时间戳；只接受比它更新的邮件。邮件时间解析失败时
        不做过滤（宁可漏过滤，也不要因为时间格式怪而永远收不到码）。
        """

    def release(self, box: Mailbox, ok: bool = True, detail: str = "") -> None:
        """回报结果：outlook 走 complete-success / complete-failed，
        cftemp 在失败时删除地址（成功则保留，便于复查）。"""

    def stats(self) -> dict:
        """通道库存统计（必须做到无凭据也不抛异常）。"""
        return {"ok": True, "provider": self.name}

    def health(self) -> dict:
        """通道连通性体检（必须做到无凭据也不抛异常）。"""
        return {"ok": True, "provider": self.name}
