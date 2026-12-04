#!/usr/bin/env python3
"""KERNEL 云浏览器 REST 客户端（纯标准库，内联自 workspace 的 kernel-cloud-browser skill）。

只保留 quick-farm 用到的那部分：会话增删查、REPL、Playwright execute、
截图、浏览器内 curl、代理资源注册。带网关（007666 proxy）适配：
   * 鉴权头 Bearer / x-api-key 自动选择
   * 网关返回的 cdp_ws_url 指向内网不可达地址，这里改写成可达 tunnel URL
   * 网关 WAF 会把 python-urllib 默认 UA 挡成 403，因此所有请求都带浏览器风格 UA

凭据只从环境变量或 .env 读：KERNEL_BASE_URL / KERNEL_API_KEY / KERNEL_AUTH_MODE /
KERNEL_PROJECT / KERNEL_CDP_URL_TEMPLATE。绝不硬编码、绝不打印。
"""
from __future__ import annotations

import json
import os
import platform
import re
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

DEFAULT_BASE_URL = "https://api.onkernel.com"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
PLACEHOLDERS = {"", "none", "xxx", "sk_xxx", "your_key", "placeholder", "changeme"}


class KernelError(RuntimeError):
    def __init__(self, status: int, body: str, *, path: str = "") -> None:
        super().__init__(f"kernel {status} {path}: {body[:400]}")
        self.status = status
        self.body = body
        self.path = path


class KernelWriteUnknownError(KernelError):
    """非幂等写在断连/408/5xx 后结果未知——不要自动重放。"""


# ---------------------------------------------------------------- env


def _parse_dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip('"').strip("'")
        if key:
            out[key] = val
    return out


def _usable(value: str | None) -> bool:
    return bool(value) and value.strip().lower() not in PLACEHOLDERS


ENV_CANDIDATES = (".env", "bot.env")


def find_env_file(start: Path | None = None) -> Path | None:
    """从给定目录向上找 .env / bot.env（quick-farm 仓库根、re-workspace 根都能命中）。"""
    env_override = os.environ.get("KERNEL_ENV_FILE")
    if env_override:
        p = Path(env_override).expanduser()
        return p if p.is_file() else None
    cur = (start or Path(__file__).resolve().parent).resolve()
    for cand in [cur, *(cur.parents)]:
        for name in ENV_CANDIDATES:
            p = cand / name
            if p.is_file():
                return p
    return None


def load_env_into_environ(path: str | Path | None = None) -> Path | None:
    """把 .env/bot.env 的值灌进 os.environ（不覆盖已有环境变量）。"""
    target = Path(path) if path else find_env_file()
    if not target or not target.is_file():
        return None
    for key, val in _parse_dotenv(target).items():
        os.environ.setdefault(key, val)
    return target


def env(name: str, default: str | None = None) -> str | None:
    val = os.environ.get(name)
    if _usable(val):
        return val
    env_file = find_env_file()
    if env_file:
        val = _parse_dotenv(env_file).get(name)
        if _usable(val):
            return val
    return default


def env_required(name: str, hint: str) -> str:
    val = env(name)
    if not val:
        env_file = find_env_file() or Path(".env")
        raise RuntimeError(f"{name} 未配置（{hint}）。请在 {env_file} 里填好后重试。")
    return val


def _is_gateway(base_url: str, api_key: str) -> bool:
    return "/api/proxy/" in base_url or api_key.startswith("kk-gw-")


class Settings:
    def __init__(self, base_url: str, api_key: str, auth_mode: str,
                 project: str | None = None,
                 cdp_url_template: str | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.auth_mode = auth_mode
        self.project = project or ""
        self.cdp_url_template = cdp_url_template or ""
        self.is_gateway = _is_gateway(base_url, api_key)


def load_settings() -> Settings:
    base_url = env("KERNEL_BASE_URL", DEFAULT_BASE_URL) or DEFAULT_BASE_URL
    api_key = env_required(
        "KERNEL_API_KEY",
        "云浏览器 API key；直连用 dashboard.onkernel.com 的 sk_ key，"
        "网关部署用 kk-gw- key")
    auth_mode = (env("KERNEL_AUTH_MODE") or "").strip().lower()
    if auth_mode not in ("bearer", "x-api-key"):
        auth_mode = "bearer"
    return Settings(base_url, api_key, auth_mode,
                    env("KERNEL_PROJECT"), env("KERNEL_CDP_URL_TEMPLATE"))


# ---------------------------------------------------------------- client


class KernelClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @classmethod
    def from_env(cls, **kw: Any) -> "KernelClient":
        return cls(load_settings())

    @property
    def is_gateway(self) -> bool:
        return self.settings.is_gateway

    def auth_headers(self) -> dict[str, str]:
        if self.settings.auth_mode == "x-api-key":
            return {"x-api-key": self.settings.api_key}
        return {"Authorization": f"Bearer {self.settings.api_key}"}

    def cdp_url(self, browser: dict | None = None,
                session_id: str | None = None) -> str:
        if self.settings.cdp_url_template:
            return (self.settings.cdp_url_template
                    .replace("{session_id}", session_id or "")
                    .replace("{base_url}", self.settings.base_url))
        if self.is_gateway:
            sid = session_id or (browser or {}).get("session_id") or ""
            return f"{self.settings.base_url}/cdp/{sid}"
        return (browser or {}).get("cdp_ws_url") or ""

    def cdp_headers(self) -> dict[str, str]:
        return self.auth_headers() if self.is_gateway else {}

    # -- transport

    def _request(self, method: str, path: str, body: Any = None,
                 query: dict | None = None, timeout: float = 65.0,
                 raw: bool = False) -> Any:
        url = self.settings.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(
                {k: v for k, v in query.items() if v is not None})
        data = None
        headers = {"User-Agent": UA, "Accept": "application/json", **self.auth_headers()}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = resp.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")
            except Exception:
                pass
            if method.upper() in ("POST", "PUT", "PATCH", "DELETE") and (
                    exc.code == 408 or exc.code >= 500 or exc.code == 422):
                raise KernelWriteUnknownError(exc.code, detail, path=path) from None
            raise KernelError(exc.code, detail, path=path) from None
        except (urllib.error.URLError, TimeoutError) as exc:
            if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
                raise KernelWriteUnknownError(0, f"transport: {exc}", path=path) from None
            raise KernelError(0, f"transport: {exc}", path=path) from None
        if raw:
            return payload
        if not payload:
            return {}
        try:
            return json.loads(payload)
        except ValueError:
            return {"raw": payload.decode("utf-8", "replace")}

    # -- sessions

    def _normalize_browser(self, browser: Any) -> Any:
        if not isinstance(browser, dict) or not self.is_gateway:
            return browser
        sid = browser.get("session_id")
        if not sid:
            return browser
        upstream = browser.get("cdp_ws_url")
        tunnel = self.cdp_url(session_id=sid)
        if upstream and upstream != tunnel:
            browser.setdefault("cdp_ws_url_upstream", upstream)
        browser["cdp_ws_url"] = tunnel
        return browser

    def create_browser(self, **options: Any) -> dict:
        return self._normalize_browser(self._request("POST", "/browsers", options or {}))

    def list_browsers(self, status: str = "active", limit: int = 20,
                      offset: int = 0, query: str | None = None) -> list[dict]:
        browsers = self._request("GET", "/browsers", query={
            "status": status, "limit": limit, "offset": offset, "query": query})
        return [self._normalize_browser(b) for b in browsers]

    def get_browser(self, id_or_name: str) -> dict:
        return self._normalize_browser(self._request("GET", f"/browsers/{id_or_name}"))

    def update_browser(self, id_or_name: str, **fields: Any) -> dict:
        return self._request("PATCH", f"/browsers/{id_or_name}", fields)

    def delete_browser(self, id_or_name: str) -> dict:
        return self._request("DELETE", f"/browsers/{id_or_name}")

    # -- control surfaces

    def repl(self, id_or_name: str, code: str, reset: bool = False,
             timeout_sec: int = 60) -> dict:
        return self._request("POST", f"/browsers/{id_or_name}/repl",
                             {"code": code, "reset": reset,
                              "timeout_sec": timeout_sec},
                             timeout=timeout_sec + 30)

    @staticmethod
    def repl_text(response: dict) -> str:
        parts = []
        for item in (response or {}).get("content") or []:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text") or "")
        return "\n".join(parts)

    def playwright_execute(self, id_or_name: str, code: str,
                           timeout_sec: int = 60,
                           executor: str | None = None) -> dict:
        body: dict[str, Any] = {"code": code, "timeout_sec": timeout_sec}
        if executor:
            body["executor"] = executor
        return self._request("POST", f"/browsers/{id_or_name}/playwright/execute",
                             body, timeout=timeout_sec + 30)

    def playwright_run(self, id_or_name: str, code: str, **kwargs: Any) -> Any:
        response = self.playwright_execute(id_or_name, code, **kwargs)
        if not response.get("success"):
            raise KernelError(200, f"playwright execution failed: "
                                   f"{response.get('error') or response.get('stderr')}",
                              path=f"/browsers/{id_or_name}/playwright/execute")
        return response.get("result")

    def screenshot(self, id_or_name: str, path: str | Path | None = None,
                   region: dict | None = None) -> bytes:
        png = self._request("POST", f"/browsers/{id_or_name}/computer/screenshot",
                            {"region": region} if region else {}, raw=True)
        if path:
            Path(path).write_bytes(png)
        return png

    def curl(self, id_or_name: str, url: str, method: str = "GET",
             headers: dict | None = None, body: Any = None) -> dict:
        return self._request("POST", f"/browsers/{id_or_name}/curl", {
            "url": url, "method": method, "headers": headers or {},
            "body": body})

    def read_file(self, id_or_name: str, path: str) -> bytes:
        """GET /browsers/{id}/fs/read_file?path=... — 取浏览器 VM 里的文件字节。"""
        return self._request("GET", f"/browsers/{id_or_name}/fs/read_file",
                             query={"path": path}, raw=True, timeout=120)

    # -- proxy resources（可选：把自有代理注册成 KERNEL 代理，会话按名字引用）

    def list_proxies(self) -> list[dict]:
        return self._request("GET", "/proxies")

    def create_proxy(self, name: str, host: str, port: int,
                     username: str | None = None,
                     password: str | None = None) -> dict:
        config: dict[str, Any] = {"host": host, "port": int(port)}
        if username:
            config["username"] = username
        if password:
            config["password"] = password
        return self._request("POST", "/proxies",
                             {"name": name, "type": "custom", "config": config})

    @contextmanager
    def session(self, **options: Any) -> Iterator[dict]:
        """with client.session(stealth=True) as browser: ... 退出时必定删除会话。"""
        browser = self.create_browser(**options)
        try:
            yield browser
        finally:
            sid = browser.get("session_id")
            if sid:
                try:
                    self.delete_browser(sid)
                except Exception:
                    pass


def guess_host() -> str:
    return platform.node() or "quickfarm"


def slug(value: str, limit: int = 40) -> str:
    out = re.sub(r"[^a-zA-Z0-9._-]", "-", value or "")
    return (out or "s")[:limit]
