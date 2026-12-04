"""CF 临时邮箱通道：自托管 cloudflare_temp_email（例如 mail.007666.xyz）。

依赖的环境变量（一律只从环境变量读，缺了就抛点名变量的错误）：
  CFTEMP_BASE_URL     部署地址，例如 https://mail.example.com
  CFTEMP_ADMIN_AUTH   admin 密码（请求头 `x-admin-auth`）——建址/删址必需
  CFTEMP_SITE_PASSWORD 仅当部署开了站点密码时填（请求头 `x-custom-auth`）
  CFTEMP_JWT          可选：前端复制出来的地址 JWT，只读模式用
  CFTEMP_PREFIX       可选：建址前缀（默认 aws）
  CFTEMP_ENABLE_PREFIX 可选：传 `enablePrefix:true`，由服务端再拼部署级前缀

上游要点（对着 dreamhunter2333/cloudflare_temp_email 与本地部署实测）：
  * `POST /admin/new_address` → `{address, jwt, address_id, password}`，admin 免 Turnstile；
  * 读信 `GET /api/parsed_mails?limit=&offset=`（`Authorization: Bearer <jwt>`），
    结果在 `{results: [...], count: N}`，每条有 `subject` / `text` / `html` / `created_at`；
  * 删址 `DELETE /admin/delete_address/{address_id}`；
  * 名字过滤器是 `[^a-z0-9]` **删除**（不会先转小写）：`Rea-Test-1` → `eaest1`。
    在 mail.007666.xyz 上实测确认，因此 `sanitize_name()` 照抄同样的语义。
  * 部署在 Cloudflare 后面，非浏览器 UA 会直接吃 Error 1010，所以请求统一带浏览器 UA。
"""

from __future__ import annotations

import random
import re
import string
import time
import urllib.parse

from . import _http
from .base import Mailbox, MailProvider, MailProviderError
from .codes import extract_code_from_mail, is_newer_than
from .domain_policy import assert_usable_domain

# 服务端名字过滤器：DEFAULT_NAME_REGEX = /[^a-z0-9]/g，且不先做小写化。
NAME_FILTER_RE = re.compile(r"[^a-z0-9]")


def _default_prefix() -> str:
    return _http.env("CFTEMP_PREFIX", None) or "aws"


class CFTempProvider(MailProvider):
    """自托管 cloudflare_temp_email 通道（admin 模式）。"""

    name = "cftemp"

    def __init__(self, base_url: str | None = None, admin_auth: str | None = None,
                 site_password: str | None = None, jwt: str | None = None,
                 prefix: str | None = None, enable_prefix: bool | None = None,
                 domain: str | None = None, transport=None, timeout: int | None = None):
        self.base_url = str(base_url or "").strip().rstrip("/")
        self.admin_auth = str(admin_auth or "").strip()
        self.site_password = str(site_password or "").strip()
        self.jwt = str(jwt or "").strip()
        self.prefix = prefix
        self.enable_prefix = bool(enable_prefix) if enable_prefix is not None else False
        self.domain = str(domain or "").strip() or None
        self.transport = transport
        self.timeout = int(timeout or _http.env_int("CFTEMP_HTTP_TIMEOUT", 30))
        # 最近一次 release 里删址失败的原因（不抛异常，交给调用方查）
        self.last_error: str | None = None

    # ---------------------------------------------------------------- 构造
    @classmethod
    def from_env(cls, **overrides) -> "CFTempProvider":
        """从环境变量建 provider（不要求凭据齐全，便于 stats/health 不崩）。"""
        base_url = overrides.pop("base_url", None) or _http.env("CFTEMP_BASE_URL", "") or ""
        admin_auth = overrides.pop("admin_auth", None) or _http.env("CFTEMP_ADMIN_AUTH", "") or ""
        site_password = (overrides.pop("site_password", None)
                         or _http.env("CFTEMP_SITE_PASSWORD", "") or "")
        jwt = overrides.pop("jwt", None) or _http.env("CFTEMP_JWT", "") or ""
        prefix = overrides.pop("prefix", None) or _http.env("CFTEMP_PREFIX", None)
        enable_prefix = overrides.pop("enable_prefix", None)
        if enable_prefix is None:
            enable_prefix = _http.env_bool("CFTEMP_ENABLE_PREFIX", False)
        domain = overrides.pop("domain", None) or _http.env("CFTEMP_DOMAIN", None)
        return cls(base_url=base_url, admin_auth=admin_auth, site_password=site_password,
                   jwt=jwt, prefix=prefix, enable_prefix=bool(enable_prefix),
                   domain=domain, **overrides)

    # ---------------------------------------------------------------- 内部
    def _require_base(self) -> str:
        if not self.base_url:
            raise MailProviderError(
                "缺少环境变量 CFTEMP_BASE_URL：填自托管 cloudflare_temp_email 的部署地址，"
                "例如 https://mail.example.com（不要带末尾路径）"
            )
        return self.base_url

    def _require_admin(self) -> str:
        if not self.admin_auth:
            raise MailProviderError(
                "缺少环境变量 CFTEMP_ADMIN_AUTH：admin 模式下建址/删址需要部署的 admin 密码"
                "（请求头 x-admin-auth）。只想读信可以改为填 CFTEMP_JWT。"
            )
        return self.admin_auth

    def _request(self, method: str, path: str, *, params: dict | None = None,
                 body: dict | None = None, bearer: str | None = None,
                 admin: bool = False, timeout: int | None = None):
        url = self._require_base() + path
        if params:
            clean = {k: v for k, v in params.items() if v not in (None, "")}
            if clean:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(clean)
        headers: dict[str, str] = {}
        if admin:
            headers["x-admin-auth"] = self._require_admin()
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        if self.site_password:
            headers["x-custom-auth"] = self.site_password
        return _http.request_json(method, url, headers=headers, body=body,
                                  timeout=timeout or self.timeout, transport=self.transport)

    def _mail_limit(self) -> int:
        limit = _http.env_int("CFTEMP_MAIL_LIMIT", 20)
        return max(1, min(limit, 100))  # 上游 limit 只接受 1..100

    # ---------------------------------------------------------------- 名字
    @staticmethod
    def sanitize_name(name: str | None) -> str:
        """复刻服务端的名字过滤：只保留 `[a-z0-9]`，其余字符删除。

        注意是「删除」不是「转小写」：`Rea-Test-1` → `eaest1`（大写 R/T 被删掉），
        `probe.Smoke_2` → `probemoke2`。mail.007666.xyz 实测一致。
        想拿到预期地址就用纯小写字母数字前缀。
        """
        return NAME_FILTER_RE.sub("", str(name or "").strip())

    def predict_address(self, prefix: str | None = None) -> str:
        """按服务端规则预测最终地址（域名由服务端轮换时只能是近似）。"""
        name = self.sanitize_name(prefix if prefix is not None else (self.prefix or _default_prefix()))
        domain = self.domain or "<服务端分配的域名>"
        return f"{name}@{domain}"

    @staticmethod
    def _random_name(length: int = 10) -> str:
        return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))

    # ---------------------------------------------------------------- 接口
    def acquire(self, prefix: str | None = None, domain: str | None = None) -> Mailbox:
        """建一个新地址，返回可用邮箱（响应里的 jwt 就是读信凭证）。"""
        base_name = prefix if prefix is not None else self.prefix
        name = self.sanitize_name(base_name)
        if not name:
            name = f"aws{self._random_name(8)}"
        # 服务端 name 长度限制默认 1..30
        name = name[:30]
        body: dict = {"name": name, "enablePrefix": bool(self.enable_prefix)}
        chosen_domain = str(domain or self.domain or "").strip()
        if chosen_domain:
            body["domain"] = chosen_domain

        result = self._request("POST", "/admin/new_address", body=body, admin=True)
        address = (result or {}).get("address")
        if not address:
            raise MailProviderError(
                f"建址响应里没有 address：{str(result)[:200]}（检查 admin 权限与 name 是否合法）"
            )
        # ERR-837 预检查：虽然自建域名不会命中黑名单，仍然走一遍统一策略。
        assert_usable_domain(address)
        self.jwt = str(result.get("jwt") or self.jwt or "")
        return Mailbox(
            email=str(address),
            kind=self.name,
            id=str(result.get("address_id")) if result.get("address_id") is not None else None,
            token=self.jwt or None,
            meta={
                "requested_name": base_name if base_name is not None else self.prefix,
                "effective_name": name,
                "predicted_address": self.predict_address(name),
                "domain": chosen_domain or None,
                "enable_prefix": bool(self.enable_prefix),
                "base_url": self.base_url,
            },
        )

    def list_messages(self, box: Mailbox, limit: int | None = None) -> list[dict]:
        """读收件箱（`GET /api/parsed_mails`），返回 results 列表。"""
        if not box.token:
            raise MailProviderError(
                "该 Mailbox 没有地址 JWT，无法读信：用 acquire() 返回的 box，"
                "或在环境变量 CFTEMP_JWT 里给一个只读 JWT"
            )
        result = self._request(
            "GET", "/api/parsed_mails",
            params={"limit": limit or self._mail_limit(), "offset": 0},
            bearer=box.token,
        )
        if isinstance(result, dict):
            return list(result.get("results") or [])
        if isinstance(result, list):
            return list(result)
        return []

    def wait_code(self, box: Mailbox, after_ts: float | None = None,
                  timeout: int = 180, subject_hint: str | None = None) -> str | None:
        """轮询收件箱等 6 位验证码；命中返回码，超时返回 None。"""
        interval = max(1, _http.env_int("MAIL_POLL_INTERVAL", 4))
        deadline = time.time() + max(0, int(timeout))
        while True:
            try:
                messages = self.list_messages(box)
            except MailProviderError as exc:
                self.last_error = str(exc)
                messages = []
            for mail in messages:
                if subject_hint and subject_hint.lower() not in str(mail.get("subject", "")).lower():
                    continue
                if not is_newer_than(mail.get("created_at") or mail.get("date"), after_ts):
                    continue
                code = extract_code_from_mail(mail)
                if code:
                    return code
            if time.time() >= deadline:
                return None
            time.sleep(interval)

    def release(self, box: Mailbox, ok: bool = True, detail: str = "") -> None:
        """成功后保留地址（便于复查）；失败时删掉地址，保持池子干净。"""
        if ok:
            return
        if not box.id:
            self.last_error = "没有 address_id，无法删除地址"
            return
        try:
            self.delete_address(box.id)
        except MailProviderError as exc:
            # 删址失败不该中断注册流程，记录到 last_error 供调用方判断。
            self.last_error = f"删址失败：{exc}"

    def delete_address(self, address_id: str | int) -> bool:
        """`DELETE /admin/delete_address/{id}`。"""
        result = self._request("DELETE", f"/admin/delete_address/{address_id}", admin=True)
        return bool((result or {}).get("success", True))

    def list_addresses(self, limit: int = 20, offset: int = 0, query: str = "") -> dict:
        """`GET /admin/address` → `{results: [...], count: N}`。

        query 是**服务端存储名**的子串匹配，传之前先 `sanitize_name`。
        """
        params = {"limit": max(1, min(int(limit), 100)), "offset": max(0, int(offset))}
        if query:
            params["query"] = self.sanitize_name(query)
        result = self._request("GET", "/admin/address", params=params, admin=True)
        if isinstance(result, dict):
            return {"results": list(result.get("results") or []),
                    "count": result.get("count")}
        return {"results": list(result or []), "count": None}

    # 与 skill 里的命名保持一致的别名，方便跨工具复用
    admin_delete_address = delete_address
    admin_list_addresses = list_addresses

    def whoami(self, jwt: str | None = None) -> dict:
        """`GET /api/settings`：验证地址 JWT 是否有效。"""
        token = jwt or self.jwt
        if not token:
            raise MailProviderError("缺少地址 JWT：填 CFTEMP_JWT 或用 acquire() 拿一个")
        return self._request("GET", "/api/settings", bearer=token)

    # ---------------------------------------------------------------- 统计
    def stats(self) -> dict:
        """地址库存统计；任何失败都写进 `error`，不抛异常。"""
        info: dict = {
            "ok": True,
            "provider": self.name,
            "base_host": urllib.parse.urlsplit(self.base_url).netloc or None,
            "admin_configured": bool(self.admin_auth),
            "jwt_configured": bool(self.jwt),
            "site_password_configured": bool(self.site_password),
        }
        if not self.base_url:
            info.update(ok=False, error="缺少环境变量 CFTEMP_BASE_URL")
            return info
        try:
            if self.admin_auth:
                listing = self.list_addresses(limit=1)
                info["address_count"] = listing.get("count")
                info["mode"] = "admin"
            elif self.jwt:
                settings = self.whoami()
                info["mode"] = "jwt"
                info["address"] = settings.get("address")
                info["send_balance"] = settings.get("send_balance")
                info["address_count"] = None
            else:
                info.update(ok=False, mode=None,
                            error="缺少凭据：填 CFTEMP_ADMIN_AUTH（admin 模式）或 CFTEMP_JWT（只读模式）")
        except MailProviderError as exc:
            info.update(ok=False, error=str(exc))
        return info

    def health(self) -> dict:
        """连通性体检；任何失败都写进 `error`，不抛异常。"""
        info: dict = {
            "ok": False,
            "provider": self.name,
            "base_host": urllib.parse.urlsplit(self.base_url).netloc or None,
        }
        try:
            if not self.base_url:
                info["error"] = "缺少环境变量 CFTEMP_BASE_URL"
                return info
            if self.admin_auth:
                listing = self.list_addresses(limit=1)
                info.update(ok=True, mode="admin", status=200,
                            address_count=listing.get("count"), hint="")
                return info
            if self.jwt:
                settings = self.whoami()
                info.update(ok=True, mode="jwt", status=200,
                            address=settings.get("address"), hint="")
                return info
            info["error"] = "缺少凭据：填 CFTEMP_ADMIN_AUTH 或 CFTEMP_JWT"
            return info
        except _http.HttpError as exc:
            info.update(status=exc.status, error=str(exc), hint=exc.hint)
            return info
        except MailProviderError as exc:
            info["error"] = str(exc)
            return info
