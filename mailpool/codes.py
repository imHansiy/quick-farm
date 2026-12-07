"""验证码抽取：两条通道共用。

AWS 的验证码是 **6 位连续数字**。真实邮件里它可能被 HTML 标签拆开
（`<b>847</b><span>291</span>`）、被实体编码（`&#56;`），旁边还会混着
价格、日期、订单号等其它数字，因此这里按「先带上下文、再裸扫」的顺序匹配，
并过滤掉明显不是验证码的噪声。
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

# 需要的位数（AWS Quick 是 6）。
CODE_LENGTH = 6

# 带上下文的匹配：`验证码 123456` / `verification code: 123456` / `security code 123456`
_CONTEXT_RE = re.compile(
    r"(?:验证码|校验码|认证码|确认码|动态码|一次性密码"
    r"|verification\s*code|security\s*code|confirmation\s*code"
    r"|one[\s-]*time\s*(?:code|password)|passcode|otp|code)"
    r"[^0-9]{0,24}(\d{6})(?!\d)",
    re.I,
)

# 裸扫：6 位连续数字，两侧不能还是数字（所以 7 位以上的串不会命中）。
_BARE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")

# 前面紧跟这些符号的数字多半是金额/编号/百分比，而不是验证码。
_NOISE_BEFORE = set("$¥€£,.#%&*_~@")
_NOISE_AFTER = set("%$")

_TAG_RE = re.compile(r"(?s)<[^>]+>")
_WS_RE = re.compile(r"\s+")

# 邮件里可能承载正文的字段名（cftemp 有 text/html，outlook 只有 body_preview）。
TEXT_FIELDS = ("subject", "text", "html", "body_preview", "body", "content", "snippet")


def _variants(text: str) -> list[str]:
    """把一段文本展开成若干可匹配形态，按可信度排序。

    1. 标签 → 空格：普通正文；
    2. 标签 → 删除：验证码被标签拆开时的正确还原（`<b>847</b><span>291</span>`）；
    3. 再删掉所有空白：标签删除后仍被空格/换行/`&nbsp;` 拆开时的兜底。
       第三种有把两个无关数字粘起来的风险，因此只在最前面都找不到时才用。
    """
    plain = html.unescape(str(text or ""))
    tag_space = _WS_RE.sub(" ", _TAG_RE.sub(" ", plain))
    tag_none = _TAG_RE.sub("", plain)
    joined = _WS_RE.sub("", tag_none)
    out = [tag_space, tag_none]
    if joined != tag_none:
        out.append(joined)
    return out


def _is_noise(text: str, start: int, end: int) -> bool:
    """按前后紧邻字符判断这个 6 位数字是不是噪声。"""
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    if before in _NOISE_BEFORE or after in _NOISE_AFTER:
        return True
    # 邮箱地址/用户名里的数字（如 genesmith4982@outlook.com 里的 4982）不是验证码：
    # 前后 40 字符窗口里出现 `xxx@domain` 形态且数字紧贴字母时判为噪声。
    window = text[max(0, start - 40):min(len(text), end + 40)]
    if "@" in window and (before.isalnum() or after.isalnum()):
        return True
    if before.isdigit() or after.isdigit():
        return True
    return False


def extract_code(*parts: str | None) -> str | None:
    """从若干文本片段（subject/text/html/preview…）里抽 6 位验证码。

    返回字符串（保留前导 0），找不到返回 None。
    """
    sources = [str(part) for part in parts if part]
    if not sources:
        return None

    # 先把所有片段按形态展开：每个片段各自的形态 + 全部片段拼一起的形态。
    groups: list[list[str]] = []
    for source in sources:
        groups.append(_variants(source))
    if len(sources) > 1:
        groups.append(_variants("\n".join(sources)))

    # 第一轮：带上下文的命中（`验证码 123456`），误报率最低。
    for variants in groups:
        for text in variants:
            for match in _CONTEXT_RE.finditer(text):
                start, end = match.start(1), match.end(1)
                if not _is_noise(text, start, end):
                    return match.group(1)

    # 第二轮：裸扫 6 位连续数字。
    for variants in groups:
        for text in variants:
            for match in _BARE_RE.finditer(text):
                start, end = match.start(1), match.end(1)
                if not _is_noise(text, start, end):
                    return match.group(1)
    return None


def extract_code_from_mail(mail: dict | None) -> str | None:
    """从一封邮件对象里抽码：扫 subject / text / html / body_preview 等字段。"""
    if not isinstance(mail, dict):
        return None
    parts = [mail.get(field) for field in TEXT_FIELDS if mail.get(field)]
    if not parts:
        # 兜底：对象里所有字符串值都试一遍
        parts = [value for value in mail.values() if isinstance(value, str)]
    return extract_code(*parts)


def parse_timestamp(value) -> float | None:
    """尽力把邮件时间解析成 Unix 时间戳；解析不出来返回 None。

    支持：Unix 数字、ISO8601（带 Z / 带偏移）、SQLite `YYYY-MM-DD HH:MM:SS`（UTC）、
    RFC2822（IMAP 的 INTERNALDATE 风格）。统一返回 UTC 秒。
    """
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        # 毫秒时间戳兜底
        return number / 1000.0 if number > 1e11 else number

    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{9,14}", text):
        number = float(text)
        return number / 1000.0 if number > 1e11 else number

    candidate = text.replace("Z", "+00:00") if text.endswith("Z") else text
    try:
        stamp = datetime.fromisoformat(candidate)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.timestamp()
    except ValueError:
        pass

    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(text, pattern).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue

    try:
        stamp = parsedate_to_datetime(text)
        if stamp is not None:
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return stamp.timestamp()
    except (TypeError, ValueError):
        pass
    return None


def is_newer_than(value, after_ts: float | None) -> bool:
    """邮件时间是否晚于 after_ts。

    时间解析失败时返回 True（不过滤），避免因为时间格式怪就永远收不到码。
    """
    if not after_ts:
        return True
    stamp = parse_timestamp(value)
    if stamp is None:
        return True
    return stamp >= float(after_ts)
