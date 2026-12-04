"""urllib.request 薄封装：JSON 请求、浏览器 UA、统一错误、环境变量读取。

只依赖标准库。两个通道都通过本模块发请求，因此测试里既可以给 provider 注入
`transport=`，也可以直接 monkeypatch `mailpool._http.request_json`
（provider 一律以 `_http.request_json(...)` 的形式调用，保住了补丁点）。
"""

from __future__ import annotations

import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request

from .base import MailProviderError

# 内置浏览器 UA：ms.fun 边缘与 Cloudflare（Error 1010）都会拦非浏览器 UA。
DEFAULT_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# UA 环境变量优先级：通用 > 各自通道，最后回落到内置 Chrome/131。
_UA_ENV_KEYS = ("MAIL_USER_AGENT", "OEP_USER_AGENT", "OUTLOOK_USER_AGENT",
                "CFTEMP_USER_AGENT")

_PLACEHOLDERS = {"", "none", "null", "your_api_key", "your_key", "yourkey",
                 "placeholder", "changeme", "xxx", "todo", "填这里"}


def is_placeholder(value: str | None) -> bool:
    """占位符一律当作未配置，避免把 `YOUR_KEY` 当成真凭据发出去。"""
    return value is None or value.strip().lower() in _PLACEHOLDERS


def env(name: str, default: str | None = None) -> str | None:
    """读环境变量，占位符视为未配置。"""
    value = os.environ.get(name)
    if is_placeholder(value):
        return default
    return value


def env_any(*names: str, default: str | None = None) -> str | None:
    """按顺序取第一个配置好的环境变量（用于兼容旧键名）。"""
    for name in names:
        value = env(name)
        if value is not None:
            return value
    return default


def env_required(names: str | tuple[str, ...], hint: str) -> str:
    """要求必须配置的环境变量，缺失时抛出点名变量的清晰错误。

    hint 里写清「该填哪个变量、从哪拿」，不要把密钥写进消息。
    """
    candidates = (names,) if isinstance(names, str) else tuple(names)
    value = env_any(*candidates)
    if value is None:
        joined = " / ".join(candidates)
        raise MailProviderError(f"缺少环境变量 {joined}：{hint}")
    return value


def browser_ua() -> str:
    """解析使用的浏览器 UA；两个通道都默认带上它。"""
    return env_any(*_UA_ENV_KEYS, default=None) or DEFAULT_BROWSER_UA


def env_bool(name: str, default: bool = False) -> bool:
    value = env(name)
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on", "y")


def env_int(name: str, default: int) -> int:
    value = env(name)
    if value is None:
        return default
    try:
        return int(str(value).strip())
    except ValueError:
        return default


class HttpError(MailProviderError):
    """带 HTTP 状态码与响应体的上游错误。

    status 为 0 表示「连不上」或「返回的不是 JSON」（多为 WAF/Cloudflare 拦截）。
    """

    def __init__(self, status: int, body: str, url: str = "", method: str = "GET"):
        self.status = int(status)
        self.body = (body or "")[:600]
        self.url = url
        self.method = method.upper()
        super().__init__(f"HTTP {self.status} {self.method} {_safe_url(url)} :: {self.body[:200]}")

    @property
    def hint(self) -> str:
        """把常见状态码翻译成一句可操作的话（不含任何密钥）。"""
        return {
            0: "请求没能拿到 JSON：检查网络/代理，或确认没被 WAF 拦（带上浏览器 UA）",
            400: "请求参数不被接受：检查 project_key / account_id / claim_token",
            401: "凭据无效或缺失：检查 API Key（如 OEP_EXTERNAL_API_KEY、CFTEMP_ADMIN_AUTH）",
            403: "被拒绝：可能是只读 Key 做了写操作，或没带浏览器 UA 被边缘拦",
            404: "路径或 project_key 不存在：核对路由前缀与项目名",
            409: "资源冲突（如地址已存在）",
            429: "触发限流：退避后重试，不要连续猛打",
        }.get(self.status, "")


def _safe_url(url: str) -> str:
    """去掉 query，避免把 token/密钥随 URL 带进日志。"""
    try:
        parts = urllib.parse.urlsplit(url)
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except ValueError:  # pragma: no cover - url 已经异常到解析不了
        return "<url>"


def parse_json(text: str, url: str = "", status: int = 200):
    """解析响应体；空体返回 {}，非 JSON 抛出可读错误。"""
    text = (text or "").strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except ValueError:
        head = text[:200].replace("\n", " ")
        raise HttpError(status, f"响应不是 JSON（多半被 WAF/Cloudflare 拦或路由写错）：{head}",
                        url, "GET") from None


def request_json(method: str, url: str, headers: dict | None = None, body=None,
                 timeout: int = 45, raw: bool = False, transport=None):
    """发一个 JSON 请求。

    参数：
      method     HTTP 方法
      url        完整地址
      headers    自定义请求头（会自动补浏览器 UA 与 Accept）
      body       dict → JSON；str/bytes 原样发送；None → 无请求体
      timeout    秒
      raw        True 时直接返回响应文本，不做 JSON 解析
      transport  可选注入的传输实现，签名：
                 transport(method, url, headers, body, timeout, raw) -> 任意对象

    错误一律抛 `HttpError`（`MailProviderError` 子类）。
    """
    if transport is not None:
        return transport(method, url, dict(headers or {}), body, timeout, raw)

    hdrs = {k: v for k, v in (headers or {}).items() if v is not None}
    hdrs.setdefault("User-Agent", browser_ua())
    hdrs.setdefault("Accept", "application/json")

    data = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")

    request = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
    context = ssl.create_default_context()
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            status = getattr(response, "status", 200) or 200
            text = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise HttpError(exc.code, detail, url, method) from None
    except urllib.error.URLError as exc:
        raise HttpError(0, f"网络错误：{exc.reason}", url, method) from None
    except TimeoutError as exc:  # 超时既可能是 URLError 也可能是 TimeoutError
        raise HttpError(0, f"请求超时：{exc}", url, method) from None

    if raw:
        return text
    return parse_json(text, url, status)
