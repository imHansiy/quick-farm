"""Outlook 邮箱池通道：assast/outlookEmail v3.0.35 的 `/api/external/*` 对外 API。

两条用法：
  * `OutlookPoolProvider`   —— 项目池流程：start → claim → 读码 → complete-success/failed；
  * `OutlookDirectProvider` —— 直接指定一个已在池里的 Outlook 地址，只读它的验证码。

环境变量（只从环境变量读；旧键名同时兼容）：
  OEP_BASE / OUTLOOK_BASE_URL        实例地址（默认官方实例）
  OEP_EXTERNAL_API_KEY / OUTLOOK_API_KEY   对外 API Key（`X-API-Key`）
  OEP_USER_AGENT / OUTLOOK_USER_AGENT      浏览器 UA（**必须**，否则 ms.fun 边缘 403）
  OEP_PROJECT_KEY / OUTLOOK_PROJECT_KEY    项目名，默认 aws-quick
  OEP_GROUP_IDS                            建项目时要同步的分组 ID，逗号分隔，默认 1
  OUTLOOK_DIRECT_EMAIL / OEP_DIRECT_EMAIL  outlook-direct 模式下指定的邮箱

三条硬规则（实测）：
  1. 必须带浏览器 UA，否则 ms.fun 边缘返回 403（JSON 里 `Code:10010101007`）；
  2. 路径前缀必须是 `/api/external/`，少了 `/external` 会打到管理端拿 401「请先登录」；
  3. `claim` 的 HTTP 200 + `success:false` 表示**池空**，不是网络故障。
"""

from __future__ import annotations

import time
import urllib.parse

from . import _http
from .base import Mailbox, MailPoolEmpty, MailProvider, MailProviderError
from .codes import extract_code_from_mail, is_newer_than
from .domain_policy import assert_usable_domain

DEFAULT_BASE = "https://outlookemailplus-outlook-email.ms.fun"
DEFAULT_PROJECT_KEY = "aws-quick"
# 新导入的账号都在「默认分组」里；start 项目时默认同步它。
DEFAULT_GROUP_ID = 1

# 领取路由：文档与客户端用 claim-random；保留 /claim 作为兼容写法。
CLAIM_PATHS = ("claim-random", "claim")

# `folder=all` 会同时抓收件箱与垃圾箱（验证码经常落 junkemail）。
MAIL_FOLDER = "all"


class OutlookPoolProvider(MailProvider):
    """项目池通道：从池里领号 → 读码 → 回报成败。"""

    name = "outlook"

    def __init__(self, base_url: str | None = None, api_key: str | None = None,
                 user_agent: str | None = None, project_key: str = DEFAULT_PROJECT_KEY,
                 allow_claim: bool = True, *, transport=None, timeout: int | None = None,
                 group_ids: list[int] | None = None, autostart: bool = True,
                 caller_id: str | None = None, task_id: str | None = None,
                 lease_seconds: int | None = None, mail_limit: int | None = None):
        self.base_url = str(base_url or DEFAULT_BASE).strip().rstrip("/")
        self.api_key = str(api_key or "").strip()
        self.user_agent = str(user_agent or "").strip() or _http.browser_ua()
        self.project_key = str(project_key or DEFAULT_PROJECT_KEY).strip() or DEFAULT_PROJECT_KEY
        self.allow_claim = bool(allow_claim)
        self.transport = transport
        self.timeout = int(timeout or _http.env_int("OEP_HTTP_TIMEOUT", 45))
        self.group_ids = list(group_ids) if group_ids else None
        self.autostart = bool(autostart)
        self.caller_id = caller_id or _http.env("OEP_CALLER_ID", None) or "quick-farm"
        self.task_id = task_id or _http.env("OEP_TASK_ID", None) or "aws-quick-register"
        self.lease_seconds = int(lease_seconds or _http.env_int("OEP_LEASE_SECONDS", 600))
        self.mail_limit = mail_limit
        self.last_error: str | None = None

    # ---------------------------------------------------------------- 构造
    @classmethod
    def from_env(cls, **overrides) -> "OutlookPoolProvider":
        base_url = (overrides.pop("base_url", None)
                    or _http.env_any("OEP_BASE", "OUTLOOK_BASE_URL", default=None)
                    or DEFAULT_BASE)
        api_key = (overrides.pop("api_key", None)
                   or _http.env_any("OEP_EXTERNAL_API_KEY", "OUTLOOK_API_KEY", default="") or "")
        project_key = (overrides.pop("project_key", None)
                       or _http.env_any("OEP_PROJECT_KEY", "OUTLOOK_PROJECT_KEY", default=None)
                       or DEFAULT_PROJECT_KEY)
        group_ids = overrides.pop("group_ids", None)
        if group_ids is None:
            raw = _http.env("OEP_GROUP_IDS", None)
            if raw is None:
                # 新导入的账号都进「默认分组」group_id=1（见 oep-external-api skill）
                group_ids = [DEFAULT_GROUP_ID]
            else:
                group_ids = [int(item) for item in str(raw).split(",") if item.strip().isdigit()]
        return cls(base_url=base_url, api_key=api_key, project_key=project_key,
                   group_ids=group_ids, **overrides)

    # ---------------------------------------------------------------- 内部
    def _require_key(self) -> str:
        if not self.api_key:
            raise MailProviderError(
                "缺少环境变量 OEP_EXTERNAL_API_KEY（兼容 OUTLOOK_API_KEY）："
                "填 Outlook 邮箱池实例的对外 API Key（X-API-Key）"
            )
        return self.api_key

    def _headers(self) -> dict[str, str]:
        return {
            "X-API-Key": self._require_key(),
            "User-Agent": self.user_agent,
            "Accept": "application/json",
        }

    def _request(self, method: str, path: str, *, params: dict | None = None,
                 body: dict | None = None, timeout: int | None = None):
        url = self.base_url + path
        if params:
            clean = {k: v for k, v in params.items() if v not in (None, "")}
            if clean:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(clean)
        return _http.request_json(method, url, headers=self._headers(), body=body,
                                  timeout=timeout or self.timeout, transport=self.transport)

    @staticmethod
    def _project_path(key: str, suffix: str = "") -> str:
        base = f"/api/external/projects/{urllib.parse.quote(str(key), safe='')}"
        return f"{base}/{suffix}" if suffix else base

    # ---------------------------------------------------------------- 项目池
    def start_project(self, name: str | None = None, group_ids: list[int] | None = None) -> dict:
        """`POST /api/external/projects/start`：创建/补全项目范围（幂等）。"""
        body: dict = {"project_key": self.project_key}
        if name:
            body["name"] = name
        groups = group_ids if group_ids is not None else self.group_ids
        if groups:
            body["group_ids"] = [int(g) for g in groups]
        return self._request("POST", "/api/external/projects/start", body=body)

    def claim(self) -> Mailbox:
        """领取一个邮箱（`claim-random`，兼容 `/claim`）。"""
        if not self.allow_claim:
            raise MailProviderError(
                "allow_claim=False：该 provider 只允许读池（stats/health），不领取邮箱"
            )
        body = {"caller_id": self.caller_id, "task_id": self.task_id}
        if self.lease_seconds:
            body["lease_seconds"] = self.lease_seconds

        response = None
        last_error: Exception | None = None
        for suffix in CLAIM_PATHS:
            path = self._project_path(self.project_key, suffix)
            try:
                response = self._request("POST", path, body=body)
                break
            except _http.HttpError as exc:
                if exc.status != 404:
                    raise
                # 404 有两种：项目还没建（`项目不存在`），或这条路由在老实例上不存在。
                # 两种都先幂等 start 一次再重试同一路径，仍失败才换下一种写法。
                if self.autostart:
                    try:
                        self.start_project()
                        response = self._request("POST", path, body=body)
                        break
                    except _http.HttpError as retry_exc:
                        last_error = retry_exc
                        if retry_exc.status != 404:
                            raise
                else:
                    last_error = exc
        if response is None:
            if isinstance(last_error, _http.HttpError):
                raise last_error
            raise MailProviderError(f"领取失败：{last_error}")

        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(response, dict) or not response.get("success", True) or not data:
            error = (response or {}).get("error") if isinstance(response, dict) else response
            raise MailPoolEmpty(
                f"项目池没有可领取的邮箱（project_key={self.project_key}，error={error}）。"
                f"这是 HTTP 200 的 success:false，属池空而非故障：稍后重试、"
                f"或先 `POST {self._project_path(self.project_key, 'start')}` 把分组同步进项目。"
            )
        email = data.get("email") or data.get("primary_email")
        if not email:
            raise MailProviderError(f"领取响应里没有 email：{str(data)[:200]}")
        # ERR-837 预检查：outlook.com 不会被拦，但池里可能混进临时邮箱账号。
        assert_usable_domain(email)
        return Mailbox(
            email=str(email),
            kind=self.name,
            id=str(data.get("account_id")) if data.get("account_id") is not None else None,
            token=data.get("claim_token"),
            meta={
                "project_key": self.project_key,
                "project_account_id": data.get("project_account_id"),
                "account_id": data.get("account_id"),
                "claim_token": data.get("claim_token"),
                "claimed_at": data.get("claimed_at"),
                "lease_expires_at": data.get("lease_expires_at"),
                "primary_email": data.get("primary_email"),
                "group_id": data.get("group_id"),
            },
        )

    # acquire 就是 claim：保持接口统一
    def acquire(self) -> Mailbox:
        return self.claim()

    def complete(self, box: Mailbox, ok: bool = True, detail: str = "") -> dict:
        """回报结果：`complete-success` / `complete-failed`。"""
        meta = box.meta or {}
        account_id = meta.get("account_id", box.id)
        claim_token = meta.get("claim_token", box.token)
        key = meta.get("project_key") or self.project_key
        body: dict = {}
        if account_id is not None:
            body["account_id"] = int(account_id)
        if claim_token:
            body["claim_token"] = claim_token
        if detail:
            body["detail"] = str(detail)[:500]
        kind = "complete-success" if ok else "complete-failed"
        return self._request("POST", self._project_path(key, kind), body=body)

    def release_claim(self, box: Mailbox, detail: str = "") -> dict:
        """主动释放领取（`/release`），邮箱回到可领取状态。"""
        meta = box.meta or {}
        account_id = meta.get("account_id", box.id)
        claim_token = meta.get("claim_token", box.token)
        key = meta.get("project_key") or self.project_key
        body: dict = {}
        if account_id is not None:
            body["account_id"] = int(account_id)
        if claim_token:
            body["claim_token"] = claim_token
        if detail:
            body["detail"] = str(detail)[:500]
        return self._request("POST", self._project_path(key, "release"), body=body)

    def release(self, box: Mailbox, ok: bool = True, detail: str = "") -> None:
        """回报成功/失败。

        池里的号必须回报，否则会一直挂在 claiming 状态等租约超时。
        没有 claim_token / account_id（例如只读取到的号）时跳过并记录原因。
        """
        meta = box.meta or {}
        if box.kind == "outlook-direct" or meta.get("readonly"):
            self.last_error = "outlook-direct 是只读通道：不回报任何状态（号不是本进程领的）"
            return
        if not (meta.get("claim_token") or meta.get("account_id") or box.id):
            self.last_error = "没有 claim_token/account_id：不是从池里领的号，跳过回报"
            return
        try:
            self.complete(box, ok=ok, detail=detail or ("注册成功" if ok else "注册失败"))
        except _http.HttpError as exc:
            # 400/404 多半是状态已不匹配（租约超时/N 次回报），退化成 release 把号还回池子。
            if exc.status in (400, 404):
                try:
                    self.release_claim(box, detail=detail)
                    self.last_error = f"complete 失败（{exc.status}）已改为 release：{exc.body[:120]}"
                    return
                except MailProviderError as rel_exc:
                    self.last_error = f"release 也失败：{rel_exc}"
                    return
            raise

    # ---------------------------------------------------------------- 读信
    def list_messages(self, box_or_email: Mailbox | str, limit: int | None = None,
                      folder: str = MAIL_FOLDER, params: dict | None = None) -> list[dict]:
        """`GET /api/external/emails` → `emails[]`（folder=all 合并收件箱+垃圾箱）。"""
        email = box_or_email.email if isinstance(box_or_email, Mailbox) else str(box_or_email)
        query = {
            "email": email,
            "folder": folder,
            "top": max(1, min(int(limit or self.mail_limit or 20), 50)),  # 上游 top 上限 50
        }
        if params:
            query.update(params)
        result = self._request("GET", "/api/external/emails", params=query)
        if isinstance(result, dict):
            return list(result.get("emails") or [])
        return list(result or [])

    def wait_code(self, box: Mailbox, after_ts: float | None = None,
                  timeout: int = 180, subject_hint: str | None = None) -> str | None:
        """轮询 `folder=all` 等 6 位验证码；命中返回码，超时返回 None。"""
        interval = max(1, _http.env_int("MAIL_POLL_INTERVAL", 4))
        deadline = time.time() + max(0, int(timeout))
        email = box.email if isinstance(box, Mailbox) else str(box)
        while True:
            try:
                messages = self.list_messages(email)
            except MailProviderError as exc:
                self.last_error = str(exc)
                messages = []
            for mail in messages:
                if subject_hint and subject_hint.lower() not in str(mail.get("subject", "")).lower():
                    continue
                if not is_newer_than(mail.get("date"), after_ts):
                    continue
                code = extract_code_from_mail(mail)
                if code:
                    return code
            if time.time() >= deadline:
                return None
            time.sleep(interval)

    # ---------------------------------------------------------------- 统计
    def accounts(self, group_id: int | None = None) -> list[dict]:
        """`GET /api/external/accounts` → `accounts[]`。"""
        result = self._request("GET", "/api/external/accounts",
                               params={"group_id": group_id})
        if isinstance(result, dict):
            return list(result.get("accounts") or result.get("data") or [])
        return list(result or [])

    def projects(self) -> list[dict]:
        """`GET /api/external/projects` → 项目列表。"""
        result = self._request("GET", "/api/external/projects")
        if isinstance(result, dict):
            data = result.get("data")
            projects = (data or {}).get("projects") if isinstance(data, dict) else None
            return list(projects or result.get("projects") or [])
        return list(result or [])

    def project_state(self, key: str | None = None,
                      projects: list[dict] | None = None) -> dict | None:
        """本项目在项目列表里的计数信息（不存在则 None）。"""
        wanted = key or self.project_key
        for project in (projects if projects is not None else self.projects()):
            if project.get("project_key") == wanted:
                return project
        return None

    def stats(self) -> dict:
        """池子库存：账号数、项目数、本项目各状态计数；不抛异常。"""
        info: dict = {
            "ok": True,
            "provider": self.name,
            "base_host": urllib.parse.urlsplit(self.base_url).netloc or None,
            "api_key_configured": bool(self.api_key),
            "project_key": self.project_key,
            "allow_claim": self.allow_claim,
        }
        try:
            if not self.api_key:
                info.update(ok=False, error="缺少环境变量 OEP_EXTERNAL_API_KEY / OUTLOOK_API_KEY")
                return info
            accounts = self.accounts()
            projects = self.projects()
            info["account_count"] = len(accounts)
            info["accounts_sample"] = [a.get("email") for a in accounts[:5] if a.get("email")]
            info["project_count"] = len(projects)
            state = self.project_state(projects=projects)
            info["project"] = state
            info["project_available"] = (state or {}).get("available")
        except MailProviderError as exc:
            info.update(ok=False, error=str(exc))
        return info

    def health(self) -> dict:
        """连通性体检：能不能带 Key 读到账号表；不抛异常。"""
        info: dict = {
            "ok": False,
            "provider": self.name,
            "base_host": urllib.parse.urlsplit(self.base_url).netloc or None,
        }
        try:
            accounts = self.accounts()
            info.update(ok=True, status=200, account_count=len(accounts),
                        user_agent=(self.user_agent or "")[:48])
            return info
        except _http.HttpError as exc:
            info.update(status=exc.status, error=str(exc), hint=exc.hint)
            return info
        except MailProviderError as exc:
            info["error"] = str(exc)
            return info


class OutlookDirectProvider(OutlookPoolProvider):
    """直接指定一个已在池里的 Outlook 地址，只读它的验证码（不领取、不回报）。

    邮箱地址来自构造参数 `email=` 或环境变量 `OUTLOOK_DIRECT_EMAIL` / `OEP_DIRECT_EMAIL`。
    """

    name = "outlook-direct"

    def __init__(self, email: str | None = None, **kwargs):
        self.require_in_pool = bool(kwargs.pop("require_in_pool", False))
        kwargs["allow_claim"] = False
        super().__init__(**kwargs)
        self.email = str(email or "").strip()

    @classmethod
    def from_env(cls, **overrides) -> "OutlookDirectProvider":
        email = (overrides.pop("email", None)
                 or _http.env_any("OUTLOOK_DIRECT_EMAIL", "OEP_DIRECT_EMAIL", default="") or "")
        require_in_pool = overrides.pop("require_in_pool", None)
        if require_in_pool is None:
            require_in_pool = _http.env_bool("OUTLOOK_DIRECT_REQUIRE_IN_POOL", False)
        # 复用父类解析 base / key / UA 的逻辑，避免两处配置解析不一致。
        base = OutlookPoolProvider.from_env(**overrides)
        return cls(
            email=email,
            base_url=base.base_url,
            api_key=base.api_key,
            user_agent=base.user_agent,
            project_key=base.project_key,
            group_ids=base.group_ids,
            transport=base.transport,
            timeout=base.timeout,
            require_in_pool=bool(require_in_pool),
        )

    def acquire(self) -> Mailbox:
        """返回被指定的那个邮箱（不产生任何池操作）。"""
        if not self.email:
            raise MailProviderError(
                "缺少指定邮箱：设置环境变量 OUTLOOK_DIRECT_EMAIL / OEP_DIRECT_EMAIL，"
                "或 OutlookDirectProvider(email='user@outlook.com')"
            )
        assert_usable_domain(self.email)
        if self.require_in_pool and self.api_key:
            known = {str(a.get("email", "")).lower() for a in self.accounts()}
            if self.email.lower() not in known:
                raise MailProviderError(f"{self.email} 不在邮箱池账号表里（require_in_pool=True）")
        return Mailbox(email=self.email, kind=self.name, id=None, token=None,
                       meta={"readonly": True, "base_url": self.base_url})

    def release(self, box: Mailbox, ok: bool = True, detail: str = "") -> None:
        """只读模式：不做任何回报（号不是我们领的，回报状态会污染池子）。"""
        return None

    def stats(self) -> dict:
        info = super().stats()
        info.update(mode="direct", email=self.email or None)
        if self.email and info.get("ok") and info.get("account_count") is not None:
            info["in_pool"] = self.email.lower() in {
                str(email).lower() for email in info.get("accounts_sample") or []
            }
            # accounts_sample 只取前 5 个，取不到时明确标记未知，别给假阴性。
            if not info["in_pool"] and info["account_count"] > 5:
                info["in_pool"] = None
        return info

    def health(self) -> dict:
        info = super().health()
        info.update(mode="direct", email=self.email or None)
        return info
