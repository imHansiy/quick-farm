"""域名策略：公共临时邮箱域名黑名单 + ERR-837 预检查。

AWS Quick 注册时会校验邮箱域名，公共临时邮箱（一次性邮箱）域名会被直接拒绝，
错误码 **ERR-837**。所以取到邮箱后先本地拦一道，别把配额浪费在必然失败的注册上。

判定规则：
  * 域名取 `@` 之后的部分并小写、去掉末尾点；
  * 命中黑名单本身或它的子域（`x.mailinator.com` 也算）即拒绝；
  * 可以通过环境变量 `MAIL_EXTRA_TEMP_DOMAINS` 追加自建黑名单
    （逗号分隔），`MAIL_ALLOWED_DOMAINS` 做显式白名单豁免。
"""

from __future__ import annotations

import os

from .base import ERR_837_HINT, MailDomainRejected

# 常见公共临时邮箱域名。这里是「基础域名」，子域同样命中。
PUBLIC_TEMP_DOMAINS: set[str] = {
    # Mailinator 系
    "mailinator.com", "mailinator.net", "mailinator2.com", "reallymymail.com",
    "safetymail.info", "suremail.info", "tradermail.info", "veryrealemail.com",
    "mailinator.us", "notmailinator.com", "spamherelots.com", "thisisnotmyrealemail.com",
    # Temp-mail 系
    "temp-mail.org", "tempmail.com", "tempmail.net", "tempmail.org", "tempmail.dev",
    "temp-mail.io", "tempmail.plus", "tempmailo.com", "tempmail.lol", "tempmail.email",
    "temporary-mail.net", "temporarymail.com", "mytemp.email", "mohmal.com",
    "mohmal.im", "mohmal.in", "tempr.email", "discard.email", "discardmail.com",
    "discardmail.de", "spambog.com", "spambog.de", "spambog.ru",
    # Guerrilla Mail 系
    "guerrillamail.com", "guerrillamail.net", "guerrillamail.org", "guerrillamail.de",
    "guerrillamail.info", "guerrillamail.biz", "guerrillamailblock.com",
    "sharklasers.com", "grr.la", "pokemail.net", "spam4.me",
    # 1secmail / 10minutemail 系
    "1secmail.com", "1secmail.net", "1secmail.org", "1secmail.ru", "1sec-mail.com",
    "10minutemail.com", "10minutemail.net", "10minutemail.org", "10minutemail.de",
    "10minutemail.co.za", "10minemail.com", "20minutemail.com", "minuteinbox.com",
    "10mail.org", "10mail.xyz",
    # YOPmail / DropMail 系
    "yopmail.com", "yopmail.fr", "yopmail.net", "yopmail.org", "yopmail.gq",
    "cool.fr.nf", "jetable.fr.nf", "nospam.ze.tc", "courriel.fr.nf",
    "dropmail.me", "10mail.tk", "emlhub.com", "emlpro.com", "emltmp.com",
    # 其它常见一次性邮箱
    "mail.tm", "mail.gw", "maildrop.cc", "getnada.com", "nada.email", "dispostable.com",
    "trashmail.com", "trashmail.de", "trashmail.me", "trash-mail.com", "trashmailer.com",
    "fakeinbox.com", "mailnesia.com", "mailcatch.com", "mailsac.com", "mailmetrash.com",
    "throwawaymail.com", "tempmailaddress.com", "emailondeck.com", "email-fake.com",
    "tempinbox.com", "tempinbox.co.uk", "instantemailaddress.com", "mailfreeonline.com",
    "harakirimail.com", "spamgourmet.com", "mailnull.com", "spamavert.com",
    "meltmail.com", "mt2009.com", "mytrashmail.com", "no-spam.ws", "nobulk.com",
    "spam.la", "spam.su", "spamex.com", "spamfree24.org", "spamify.com",
    "spammotel.com", "spamobox.com", "spamspot.com", "spamthis.co.uk", "thankyou2010.com",
    "inboxkitten.com", "burnermail.io", "burnermail.com", "anonbox.net", "tmail.io",
    "linshiyouxiang.net", "linshiyou.com", "24mail.chacuo.net", "smail.uk",
    "mail.chatgpt.org.uk",  # GPTMail（本仓库已弃用的第三方临时邮箱）
    # 实测被 AWS 直接拒（ERR-837，2026-12-04，云浏览器注册到「姓名」步提交即报）：
    # 这两个是公共临时邮箱服务的默认域，即使服务是我们自己部署的，域名信誉依然是公共池。
    # 结论：CF 临时邮箱必须把 CFTEMP_DOMAIN 指到自有域名（如 imhansiy.com / hansiy.com），
    # 否则注册必然 ERR-837。
    "007666.xyz", "edu.007666.xyz",
    "inboxes.com", "mailpoof.com", "mailslurp.com", "mail7.io", "tempmail.altmails.com",
}


def _split_env_list(name: str) -> set[str]:
    raw = os.environ.get(name) or ""
    return {item.strip().lower().lstrip("@") for item in raw.split(",") if item.strip()}


def normalize_domain(domain: str | None) -> str:
    """域名小写、去空白、去掉末尾的点。"""
    return str(domain or "").strip().lower().rstrip(".")


def domain_of(email: str | None) -> str:
    """从邮箱地址取域名（取最后一个 `@` 之后的部分）。"""
    text = str(email or "").strip()
    if "@" not in text:
        return ""
    return normalize_domain(text.rsplit("@", 1)[1])


def is_public_temp_domain(domain: str | None) -> bool:
    """域名是否属于公共临时邮箱（含其子域）。"""
    name = normalize_domain(domain)
    if not name:
        return False
    if name in _split_env_list("MAIL_ALLOWED_DOMAINS"):
        return False
    blocked = PUBLIC_TEMP_DOMAINS | _split_env_list("MAIL_EXTRA_TEMP_DOMAINS")
    if name in blocked:
        return True
    return any(name.endswith("." + base) for base in blocked)


def assert_usable_domain(email: str | None) -> None:
    """邮箱域名可用性检查；不可用时抛 `MailDomainRejected`（消息带 ERR-837）。"""
    address = str(email or "").strip()
    if not address or "@" not in address:
        raise MailDomainRejected(f"邮箱地址不合法：{address!r}")
    domain = domain_of(address)
    if not domain or "." not in domain:
        raise MailDomainRejected(f"邮箱域名不合法：{address!r}")
    if is_public_temp_domain(domain):
        raise MailDomainRejected(
            f"{address} 使用了公共临时邮箱域名 {domain}；{ERR_837_HINT}。"
            f"请改用自有域名（如 CFTEMP_BASE_URL 对应的部署域名）或 Outlook 邮箱池的账号。"
        )
