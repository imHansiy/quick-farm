"""mailpool 离线单元测试。

不联网：所有 HTTP 都走注入的 `FakeTransport`（或 monkeypatch
`mailpool._http.request_json`），按「方法 + 路径」匹配预置响应，
并断言请求头/请求体里的关键字段。

运行方式（在仓库根目录）：

    python3 -m unittest discover -s tests -v
    python3 -m pytest -q            # 需要环境里有 pytest
"""

from __future__ import annotations

import copy
import os
import sys
import unittest
import unittest.mock  # 供 patch.dict / patch.object / assertRaises 使用
import urllib.parse
from pathlib import Path

# 保证从任意工作目录都能 import mailpool（unittest discover 的 sys.path 行为不一致）
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mailpool  # noqa: E402
from mailpool import _http  # noqa: E402
from mailpool.base import Mailbox, MailDomainRejected, MailPoolEmpty, MailProviderError  # noqa: E402
from mailpool.cftemp import CFTempProvider  # noqa: E402
from mailpool.codes import extract_code, extract_code_from_mail, parse_timestamp  # noqa: E402
from mailpool.domain_policy import assert_usable_domain, is_public_temp_domain  # noqa: E402
from mailpool.outlook import OutlookDirectProvider, OutlookPoolProvider  # noqa: E402
from mailpool.registry import get_provider, providers  # noqa: E402


class Route:
    """一条预置路由：命中方法+路径后返回 payload（或抛 HttpError）。"""

    def __init__(self, method: str, path: str, payload, status: int = 200, query: dict | None = None):
        self.method = method.upper()
        self.path = path
        self.payload = payload
        self.status = status
        self.query = query or {}

    def matches(self, method: str, path: str, query: dict) -> bool:
        if self.method != method.upper() or self.path != path:
            return False
        for key, value in self.query.items():
            if query.get(key) != [str(value)]:
                return False
        return True


class FakeTransport:
    """假 HTTP：记录每次调用，按路由表应答；未预置的路由直接失败（防真联网）。"""

    def __init__(self, routes: list[Route] | None = None):
        self.routes: list[Route] = list(routes or [])
        self.calls: list[dict] = []
        self.counters: dict[tuple[str, str], int] = {}

    def add(self, method: str, path: str, payload, status: int = 200, query: dict | None = None):
        self.routes.append(Route(method, path, payload, status, query))
        return self

    # 供断言用的便捷查询
    def urls(self, method: str | None = None) -> list[str]:
        return [call["url"] for call in self.calls
                if method is None or call["method"] == method.upper()]

    def paths(self, method: str | None = None) -> list[str]:
        return [urllib.parse.urlsplit(url).path for url in self.urls(method)]

    def call(self, method: str, path: str) -> dict:
        for call in self.calls:
            if call["method"] == method.upper() and urllib.parse.urlsplit(call["url"]).path == path:
                return call
        raise AssertionError(f"没有对 {method} {path} 的调用；实际调用：{self.paths()}")

    def __call__(self, method, url, headers, body, timeout, raw):
        parsed = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parsed.query)
        self.calls.append({
            "method": method.upper(),
            "url": url,
            "path": parsed.path,
            "query": query,
            "headers": dict(headers or {}),
            "body": body,
        })
        for route in self.routes:
            if not route.matches(method, parsed.path, query):
                continue
            key = (route.method, route.path)
            self.counters[key] = self.counters.get(key, 0) + 1
            payload = route.payload
            if callable(payload):
                payload = payload(self.counters[key], query)
            if isinstance(payload, tuple):  # (status, payload) 形式
                status, payload = payload
            else:
                status = route.status
            if status >= 400:
                text = payload if isinstance(payload, str) else _json(payload)
                raise _http.HttpError(status, text, url, method)
            if raw:
                return payload if isinstance(payload, str) else _json(payload)
            return copy.deepcopy(payload)
        raise AssertionError(f"未预置的路由：{method} {parsed.path}?{parsed.query}")


def _json(value) -> str:
    import json
    return json.dumps(value, ensure_ascii=False)


AWS_MAIL_SUBJECT = "Your AWS verification code"


class CFTempTests(unittest.TestCase):
    """CF 临时邮箱：建址 → 读码 → 删址。"""

    BASE = "https://mail.example.test"
    ADMIN = "admin-secret-value"

    def _transport(self) -> FakeTransport:
        return (FakeTransport()
                .add("POST", "/admin/new_address",
                     {"address": "awsquick1@imhansiy.com", "jwt": "jwt-address-1",
                      "address_id": 42, "password": None})
                .add("GET", "/api/parsed_mails",
                     {"results": [{"id": 7, "subject": AWS_MAIL_SUBJECT,
                                   "text": "Your AWS verification code is 123456",
                                   "html": "<p>Your AWS verification code is <b>123456</b></p>",
                                   "created_at": "2026-12-04 10:00:00"}],
                      "count": 1})
                .add("DELETE", "/admin/delete_address/42", {"success": True})
                .add("GET", "/admin/address",
                     {"results": [{"id": 42, "name": "awsquick1@imhansiy.com"}], "count": 13}))

    def _provider(self, transport: FakeTransport) -> CFTempProvider:
        return CFTempProvider(base_url=self.BASE, admin_auth=self.ADMIN,
                              prefix="aws-quick-1", transport=transport)

    def test_acquire_read_code_delete(self):
        transport = self._transport()
        provider = self._provider(transport)

        box = provider.acquire()
        self.assertEqual(box.email, "awsquick1@imhansiy.com")
        self.assertEqual(box.kind, "cftemp")
        self.assertEqual(box.id, "42")
        self.assertEqual(box.token, "jwt-address-1")
        self.assertNotIn("admin-secret-value", repr(box))

        create = transport.call("POST", "/admin/new_address")
        self.assertEqual(create["headers"]["x-admin-auth"], self.ADMIN)
        self.assertEqual(create["body"], {"name": "awsquick1", "enablePrefix": False})
        # 没指定 domain 时域名由服务端轮换，只能预测本地部分
        self.assertEqual(box.meta["predicted_address"], "awsquick1@<服务端分配的域名>")
        self.assertTrue(provider.predict_address("aws-quick-1").startswith("awsquick1@"))

        code = provider.wait_code(box, timeout=0)
        self.assertEqual(code, "123456")
        read = transport.call("GET", "/api/parsed_mails")
        self.assertEqual(read["headers"]["Authorization"], "Bearer jwt-address-1")

        provider.release(box, ok=False, detail="注册失败")
        self.assertEqual(transport.paths("DELETE"), ["/admin/delete_address/42"])
        self.assertIsNone(provider.last_error)

    def test_release_keeps_address_on_success(self):
        transport = self._transport()
        provider = self._provider(transport)
        box = provider.acquire()
        provider.release(box, ok=True)
        self.assertEqual(transport.paths("DELETE"), [])

    def test_sanitize_matches_server_filter(self):
        # 服务端把 [^a-z0-9] 删掉（不是转小写）：mail.007666.xyz 实测一致
        self.assertEqual(CFTempProvider.sanitize_name("Rea-Test-1"), "eaest1")
        self.assertEqual(CFTempProvider.sanitize_name("probe.Smoke_2"), "probemoke2")
        self.assertEqual(CFTempProvider.sanitize_name("aws-quick-1"), "awsquick1")
        provider = CFTempProvider(base_url=self.BASE, admin_auth=self.ADMIN, domain="imhansiy.com")
        self.assertEqual(provider.predict_address("Rea-Test-1"), "eaest1@imhansiy.com")

    def test_wait_code_filters_old_mail(self):
        transport = (FakeTransport()
                     .add("POST", "/admin/new_address",
                          {"address": "awsold@imhansiy.com", "jwt": "jwt-old", "address_id": 1})
                     .add("GET", "/api/parsed_mails",
                          {"results": [{"id": 1, "subject": AWS_MAIL_SUBJECT,
                                        "text": "verification code is 111111",
                                        "created_at": "2026-12-01 00:00:00"}], "count": 1}))
        provider = self._provider(transport)
        box = provider.acquire()
        cutoff = parse_timestamp("2026-12-04 00:00:00")
        self.assertIsNone(provider.wait_code(box, after_ts=cutoff, timeout=0))
        # 不过滤时同一个邮箱能抽到码
        self.assertEqual(provider.wait_code(box, timeout=0), "111111")

    def test_wait_code_accepts_mail_with_unparsable_date(self):
        transport = (FakeTransport()
                     .add("POST", "/admin/new_address",
                          {"address": "awsbad@imhansiy.com", "jwt": "jwt-bad", "address_id": 2})
                     .add("GET", "/api/parsed_mails",
                          {"results": [{"id": 2, "subject": AWS_MAIL_SUBJECT,
                                        "text": "verification code 222222",
                                        "created_at": "not-a-date"}], "count": 1}))
        provider = self._provider(transport)
        box = provider.acquire()
        self.assertEqual(provider.wait_code(box, after_ts=parse_timestamp("2030-01-01 00:00:00"),
                                            timeout=0), "222222")

    def test_site_password_header(self):
        transport = self._transport()
        provider = CFTempProvider(base_url=self.BASE, admin_auth=self.ADMIN,
                                  site_password="site-pw", transport=transport, prefix="aws")
        box = provider.acquire()
        provider.wait_code(box, timeout=0)
        self.assertEqual(transport.call("GET", "/api/parsed_mails")["headers"]["x-custom-auth"],
                         "site-pw")

    def test_acquire_errors_name_the_variable(self):
        empty = CFTempProvider(base_url="", admin_auth="", transport=FakeTransport())
        with self.assertRaises(MailProviderError) as ctx:
            empty.acquire()
        self.assertIn("CFTEMP_BASE_URL", str(ctx.exception))

        no_admin = CFTempProvider(base_url=self.BASE, admin_auth="", transport=FakeTransport())
        with self.assertRaises(MailProviderError) as ctx:
            no_admin.acquire()
        self.assertIn("CFTEMP_ADMIN_AUTH", str(ctx.exception))

    def test_stats_and_health(self):
        transport = self._transport()
        provider = self._provider(transport)
        stats = provider.stats()
        self.assertTrue(stats["ok"])
        self.assertEqual(stats["address_count"], 13)
        self.assertEqual(stats["mode"], "admin")
        health = provider.health()
        self.assertTrue(health["ok"])
        self.assertEqual(health["status"], 200)

    def test_delete_failure_is_recorded_not_raised(self):
        transport = (FakeTransport()
                     .add("POST", "/admin/new_address",
                          {"address": "awsx@imhansiy.com", "jwt": "jwt-x", "address_id": 9})
                     .add("DELETE", "/admin/delete_address/9", {"error": "boom"}, status=500))
        provider = self._provider(transport)
        box = provider.acquire()
        provider.release(box, ok=False)
        self.assertIn("删址失败", provider.last_error or "")


class OutlookPoolTests(unittest.TestCase):
    """Outlook 邮箱池：claim → 读码（junkemail）→ complete-success。"""

    BASE = "https://outlook.example.test"
    KEY = "oep_test_key_123"

    def _transport(self, claim_payload=None, claim_status=200) -> FakeTransport:
        transport = FakeTransport()
        transport.add("POST", "/api/external/projects/aws-quick/claim-random",
                      claim_payload if claim_payload is not None else {
                          "success": True,
                          "data": {"project_key": "aws-quick", "account_id": 12,
                                   "email": "GeneSmith4982@outlook.com",
                                   "primary_email": "GeneSmith4982@outlook.com",
                                   "claim_token": "pclm_test", "group_id": 1,
                                   "lease_expires_at": "2026-12-04T11:00:00Z"},
                      }, status=claim_status)
        transport.add("GET", "/api/external/emails", {
            "success": True, "requested_email": "GeneSmith4982@outlook.com",
            "resolved_email": "GeneSmith4982@outlook.com", "method": "Graph API",
            "emails": [
                {"id": "AAMk1", "subject": "Welcome to something", "folder": "inbox",
                 "from": "hi@example.com", "date": "2026-12-03T00:00:00Z",
                 "body_preview": "Welcome aboard, no code here."},
                {"id": "AAMk2", "subject": AWS_MAIL_SUBJECT, "folder": "junkemail",
                 "from": "no-reply@signin.aws", "date": "2026-12-04T06:37:19Z",
                 "body_preview": "Your AWS verification code is 654321"},
            ]})
        transport.add("POST", "/api/external/projects/aws-quick/complete-success",
                      {"success": True, "data": {"status": "done"}})
        transport.add("POST", "/api/external/projects/aws-quick/complete-failed",
                      {"success": True, "data": {"status": "failed"}})
        transport.add("POST", "/api/external/projects/aws-quick/release", {"success": True})
        transport.add("POST", "/api/external/projects/start",
                      {"success": True, "data": {"project_key": "aws-quick"}})
        transport.add("GET", "/api/external/accounts",
                      {"success": True, "accounts": [{"id": 2, "email": "GeneSmith4982@outlook.com",
                                                      "group_id": 1}]})
        transport.add("GET", "/api/external/projects",
                      {"success": True, "total": 1,
                       "data": {"projects": [{"project_key": "aws-quick", "name": "AWS Quick",
                                              "total": 3, "available": 2, "claimed": 1,
                                              "success": 0, "failed": 0}]}})
        return transport

    def _provider(self, transport: FakeTransport) -> OutlookPoolProvider:
        return OutlookPoolProvider(base_url=self.BASE, api_key=self.KEY,
                                   user_agent="Mozilla/5.0 test-agent",
                                   project_key="aws-quick", transport=transport)

    def test_claim_read_code_complete_success(self):
        transport = self._transport()
        provider = self._provider(transport)

        box = provider.acquire()
        self.assertEqual(box.email, "GeneSmith4982@outlook.com")
        self.assertEqual(box.kind, "outlook")
        self.assertEqual(box.id, "12")
        self.assertEqual(box.token, "pclm_test")
        self.assertEqual(box.meta["claim_token"], "pclm_test")

        claim = transport.call("POST", "/api/external/projects/aws-quick/claim-random")
        self.assertEqual(claim["headers"]["X-API-Key"], self.KEY)
        self.assertIn("Mozilla", claim["headers"]["User-Agent"])
        self.assertEqual(claim["body"]["caller_id"], "quick-farm")

        # 验证码在 junkemail 里，folder=all 必须带上
        code = provider.wait_code(box, timeout=0)
        self.assertEqual(code, "654321")
        read = transport.call("GET", "/api/external/emails")
        self.assertEqual(read["query"]["folder"], ["all"])
        self.assertEqual(read["query"]["email"], ["GeneSmith4982@outlook.com"])

        provider.release(box, ok=True, detail="注册成功")
        done = transport.call("POST", "/api/external/projects/aws-quick/complete-success")
        self.assertEqual(done["body"]["account_id"], 12)
        self.assertEqual(done["body"]["claim_token"], "pclm_test")

    def test_release_failed_uses_complete_failed(self):
        transport = self._transport()
        provider = self._provider(transport)
        box = provider.acquire()
        provider.release(box, ok=False, detail="手机号不可用")
        failed = transport.call("POST", "/api/external/projects/aws-quick/complete-failed")
        self.assertEqual(failed["body"]["detail"], "手机号不可用")
        self.assertEqual(failed["body"]["account_id"], 12)

    def test_release_falls_back_to_release_on_mismatch(self):
        transport = self._transport()
        transport.routes = [route for route in transport.routes
                            if not route.path.endswith("complete-success")]
        transport.add("POST", "/api/external/projects/aws-quick/complete-success",
                      {"error": "项目账号状态不匹配"}, status=400)
        provider = self._provider(transport)
        box = provider.acquire()
        provider.release(box, ok=True)
        self.assertIn("release", provider.last_error or "")
        self.assertIn("/api/external/projects/aws-quick/release", transport.paths("POST"))

    def test_pool_empty_is_not_a_fault(self):
        transport = self._transport(claim_payload={"success": False,
                                                  "error": "没有可领取的项目邮箱"})
        provider = self._provider(transport)
        with self.assertRaises(MailPoolEmpty) as ctx:
            provider.acquire()
        message = str(ctx.exception)
        self.assertIn("池空", message)
        self.assertIn("success:false", message)
        self.assertNotIn(self.KEY, message)
        # 池空不会再打 start
        self.assertNotIn("/api/external/projects/start", transport.paths("POST"))

    def test_claim_autostarts_project_when_missing(self):
        transport = self._transport()
        calls = {"n": 0}

        def claim_payload(n, query):
            calls["n"] += 1
            if calls["n"] == 1:
                return (404, {"success": False, "error": "项目不存在"})
            return (200, {"success": True, "data": {"email": "Late@outlook.com",
                                                    "account_id": 5, "claim_token": "pclm_late"}})

        transport.routes = [route for route in transport.routes
                            if not route.path.endswith("claim-random")]
        transport.add("POST", "/api/external/projects/aws-quick/claim-random", claim_payload)
        provider = self._provider(transport)
        box = provider.acquire()
        self.assertEqual(box.email, "Late@outlook.com")
        self.assertIn("/api/external/projects/start", transport.paths("POST"))
        self.assertEqual(calls["n"], 2)

    def test_from_env_defaults_project_and_group(self):
        with unittest.mock.patch.dict(os.environ, {}, clear=False):
            for key in ("OEP_BASE", "OUTLOOK_BASE_URL", "OEP_EXTERNAL_API_KEY", "OUTLOOK_API_KEY",
                        "OEP_PROJECT_KEY", "OUTLOOK_PROJECT_KEY", "OEP_GROUP_IDS"):
                os.environ.pop(key, None)
            transport = self._transport()
            transport.routes = [route for route in transport.routes
                                if not route.path.endswith("claim-random")]
            calls = {"n": 0}

            def claim_payload(n, query):
                calls["n"] += 1
                return (404, {"success": False, "error": "项目不存在"}) if calls["n"] == 1 \
                    else (200, {"success": True, "data": {"email": "Env@outlook.com",
                                                          "account_id": 3,
                                                          "claim_token": "pclm_env"}})

            transport.add("POST", "/api/external/projects/aws-quick/claim-random", claim_payload)
            os.environ["OEP_EXTERNAL_API_KEY"] = self.KEY
            os.environ["OEP_BASE"] = self.BASE
            provider = OutlookPoolProvider.from_env(transport=transport)
            self.assertEqual(provider.project_key, "aws-quick")
            box = provider.acquire()
            self.assertEqual(box.email, "Env@outlook.com")
            start = transport.call("POST", "/api/external/projects/start")
            self.assertEqual(start["body"], {"project_key": "aws-quick", "group_ids": [1]})

    def test_claim_route_fallback(self):
        transport = self._transport()
        transport.routes = [route for route in transport.routes
                            if not route.path.endswith("claim-random")]
        # 老实例没有 claim-random 路由 → 404，客户端应退回 /claim
        transport.add("POST", "/api/external/projects/aws-quick/claim-random",
                      {"success": False, "error": "Not Found"}, status=404)
        transport.add("POST", "/api/external/projects/aws-quick/claim",
                      {"success": True, "data": {"email": "Alt@outlook.com",
                                                 "account_id": 7, "claim_token": "pclm_alt"}})
        provider = self._provider(transport)
        box = provider.acquire()
        self.assertEqual(box.email, "Alt@outlook.com")
        self.assertIn("/api/external/projects/aws-quick/claim", transport.paths("POST"))

    def test_allow_claim_false_refuses_to_claim(self):
        transport = self._transport()
        provider = OutlookPoolProvider(base_url=self.BASE, api_key=self.KEY,
                                       transport=transport, allow_claim=False)
        with self.assertRaises(MailProviderError) as ctx:
            provider.acquire()
        self.assertIn("allow_claim", str(ctx.exception))
        self.assertEqual(transport.calls, [])

    def test_stats_and_health(self):
        transport = self._transport()
        provider = self._provider(transport)
        stats = provider.stats()
        self.assertTrue(stats["ok"])
        self.assertEqual(stats["account_count"], 1)
        self.assertEqual(stats["project_available"], 2)
        self.assertTrue(stats["api_key_configured"])
        self.assertNotIn(self.KEY, str(stats))
        health = provider.health()
        self.assertTrue(health["ok"])
        self.assertEqual(health["account_count"], 1)

    def test_acquire_without_key_names_variable(self):
        provider = OutlookPoolProvider(base_url=self.BASE, api_key="", transport=FakeTransport())
        with self.assertRaises(MailProviderError) as ctx:
            provider.acquire()
        self.assertIn("OEP_EXTERNAL_API_KEY", str(ctx.exception))


class OutlookDirectTests(unittest.TestCase):
    """直接指定邮箱：只读验证码，不领号、不回报。"""

    def test_read_code_and_no_release(self):
        transport = (FakeTransport()
                     .add("GET", "/api/external/emails",
                          {"success": True, "emails": [
                              {"id": "m1", "subject": "Confirm your email",
                               "folder": "inbox", "date": "2026-12-04T06:37:19Z",
                               "body_preview": "Confirmation code 629419"}]}))
        provider = OutlookDirectProvider(email="GeneSmith4982@outlook.com",
                                         base_url="https://outlook.example.test",
                                         api_key="oep_x", transport=transport)
        box = provider.acquire()
        self.assertEqual(box.email, "GeneSmith4982@outlook.com")
        self.assertEqual(box.kind, "outlook-direct")
        self.assertIsNone(box.token)
        self.assertEqual(provider.wait_code(box, timeout=0), "629419")
        provider.release(box, ok=True)
        self.assertEqual(transport.paths("POST"), [])

    def test_requires_an_email(self):
        provider = OutlookDirectProvider(base_url="https://outlook.example.test",
                                         api_key="oep_x", transport=FakeTransport())
        with self.assertRaises(MailProviderError) as ctx:
            provider.acquire()
        self.assertIn("OUTLOOK_DIRECT_EMAIL", str(ctx.exception))

    def test_rejects_public_temp_domain(self):
        provider = OutlookDirectProvider(email="someone@yopmail.com",
                                         base_url="https://outlook.example.test",
                                         api_key="oep_x", transport=FakeTransport())
        with self.assertRaises(MailDomainRejected) as ctx:
            provider.acquire()
        self.assertIn("ERR-837", str(ctx.exception))


class DomainPolicyTests(unittest.TestCase):
    """公共临时域名黑名单 + ERR-837 提示。"""

    def test_blocks_common_public_temp_domains(self):
        for domain in ("mailinator.com", "temp-mail.org", "guerrillamail.com", "1secmail.com",
                       "10minutemail.com", "yopmail.com", "dropmail.me", "mail.chatgpt.org.uk",
                       "maildrop.cc"):
            with self.subTest(domain=domain):
                self.assertTrue(is_public_temp_domain(domain))
                with self.assertRaises(MailDomainRejected) as ctx:
                    assert_usable_domain(f"aws{domain.split('.')[0]}@{domain}")
                self.assertIn("ERR-837", str(ctx.exception))
                self.assertIn("ERR-837", mailpool.ERR_837_HINT)

    def test_blocks_subdomains(self):
        self.assertTrue(is_public_temp_domain("sub.mailinator.com"))
        self.assertTrue(is_public_temp_domain("MAILINATOR.COM."))

    def test_allows_own_domain_and_outlook(self):
        self.assertFalse(is_public_temp_domain("imhansiy.com"))
        self.assertFalse(is_public_temp_domain("hansiy.edu.kg"))
        self.assertFalse(is_public_temp_domain("outlook.com"))
        self.assertFalse(is_public_temp_domain("gmail.com"))
        self.assertIsNone(assert_usable_domain("aws123@imhansiy.com"))
        self.assertIsNone(assert_usable_domain("GeneSmith4982@outlook.com"))

    def test_malformed_addresses(self):
        for bad in ("", "not-an-email", "a@localhost"):
            with self.subTest(bad=bad):
                with self.assertRaises(MailDomainRejected):
                    assert_usable_domain(bad)

    def test_env_hooks(self):
        with unittest.mock.patch.dict(os.environ, {"MAIL_EXTRA_TEMP_DOMAINS": "mydomain.test"}):
            self.assertTrue(is_public_temp_domain("x.mydomain.test"))
        with unittest.mock.patch.dict(os.environ, {"MAIL_ALLOWED_DOMAINS": "mailinator.com"}):
            self.assertFalse(is_public_temp_domain("mailinator.com"))


class CodeExtractionTests(unittest.TestCase):
    """抽码：跨标签、噪声过滤、字段扫描。"""

    def test_code_split_across_html_tags(self):
        self.assertEqual(extract_code("<div>Your verification code: <b>847</b><span>291</span></div>"),
                         "847291")
        self.assertEqual(extract_code("<p>验证码：<b>12</b><b>34</b><b>56</b></p>"), "123456")

    def test_html_entities(self):
        self.assertEqual(extract_code("<div>Your code is &#53;5&#48;102</div>"), "550102")

    def test_filters_noise(self):
        self.assertIsNone(extract_code("Invoice total $123456 due today",
                                       "Order No.1234567 shipped",
                                       "Date 2026-12-04, qty 12",
                                       "折扣 100%"))
        # 逗号/百分号紧贴的数字当作噪声
        self.assertIsNone(extract_code("amount: ,123456,"))
        self.assertIsNone(extract_code("share 123456%"))

    def test_context_match_wins_over_bare_digits(self):
        # 正文里先出现金额，后面才是验证码：带上下文的那一段优先
        text = "Total $999999 paid. Your AWS verification code is 246810"
        self.assertEqual(extract_code(text), "246810")

    def test_aws_style_mails(self):
        self.assertEqual(extract_code("Your AWS verification code", "The code is 314159."),
                         "314159")
        self.assertEqual(extract_code("", "<p>Verification code: <b>007007</b></p>"), "007007")

    def test_scan_mail_fields(self):
        mail = {"subject": "Verify your email", "body_preview": "security code: 406366",
                "date": "2026-12-01T02:51:01Z"}
        self.assertEqual(extract_code_from_mail(mail), "406366")
        self.assertIsNone(extract_code_from_mail({"subject": "hi", "body_preview": "nothing here"}))
        self.assertIsNone(extract_code_from_mail(None))

    def test_parse_timestamp_variants(self):
        self.assertIsNotNone(parse_timestamp("2026-12-04T06:37:19Z"))
        self.assertIsNotNone(parse_timestamp("2026-12-04 10:00:00"))
        self.assertIsNotNone(parse_timestamp("Tue, 14 Apr 2026 08:20:50 +0000 (UTC)"))
        self.assertIsNotNone(parse_timestamp(1764832639))
        self.assertIsNone(parse_timestamp("not-a-date"))
        self.assertIsNone(parse_timestamp(None))
        # UTC 解析一致：两种写法同一时刻
        self.assertEqual(parse_timestamp("2026-12-04 06:37:19"),
                         parse_timestamp("2026-12-04T06:37:19Z"))


class RegistryTests(unittest.TestCase):
    """注册表与无凭据时的 stats/health。"""

    def test_providers_registry(self):
        table = providers()
        self.assertEqual(set(table), {"cftemp", "outlook", "outlook-direct"})
        for cls in table.values():
            self.assertTrue(issubclass(cls, mailpool.MailProvider))

    def test_get_provider_default_and_env_switch(self):
        with unittest.mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MAIL_PROVIDER", None)
            self.assertIsInstance(get_provider(), CFTempProvider)
            os.environ["MAIL_PROVIDER"] = "outlook"
            self.assertIsInstance(get_provider(), OutlookPoolProvider)
            self.assertIsInstance(get_provider("outlook-direct"), OutlookDirectProvider)
            self.assertIsInstance(get_provider("CFTEMP"), CFTempProvider)

    def test_unknown_provider_lists_choices(self):
        with self.assertRaises(MailProviderError) as ctx:
            get_provider("does-not-exist")
        self.assertIn("cftemp", str(ctx.exception))

    def test_get_provider_passes_kwargs(self):
        provider = get_provider("outlook", base_url="https://x.test", api_key="k",
                                project_key="custom-key")
        self.assertEqual(provider.project_key, "custom-key")
        self.assertEqual(provider.base_url, "https://x.test")

    def test_stats_and_health_without_credentials(self):
        cftemp = CFTempProvider(base_url="", admin_auth="", transport=FakeTransport())
        stats = cftemp.stats()
        self.assertFalse(stats["ok"])
        self.assertIn("CFTEMP_BASE_URL", stats["error"])
        health = cftemp.health()
        self.assertFalse(health["ok"])
        self.assertIn("CFTEMP_BASE_URL", health["error"])

        outlook = OutlookPoolProvider(base_url="https://outlook.example.test", api_key="",
                                      transport=FakeTransport())
        stats = outlook.stats()
        self.assertFalse(stats["ok"])
        self.assertIn("OEP_EXTERNAL_API_KEY", stats["error"])
        health = outlook.health()
        self.assertFalse(health["ok"])
        self.assertIn("OEP_EXTERNAL_API_KEY", health["error"])

    def test_stats_never_leak_key(self):
        transport = (FakeTransport()
                     .add("GET", "/api/external/accounts", {"success": True, "accounts": []})
                     .add("GET", "/api/external/projects", {"success": True, "data": {"projects": []}}))
        provider = OutlookPoolProvider(base_url="https://outlook.example.test",
                                       api_key="super-secret-key-42", transport=transport)
        self.assertNotIn("super-secret-key-42", repr(provider.stats()))
        self.assertNotIn("super-secret-key-42", str(provider.health()))

    def test_health_maps_http_errors(self):
        transport = FakeTransport().add(
            "GET", "/api/external/accounts",
            {"Code": 10010101007, "Message": "no browser UA"}, status=403)
        provider = OutlookPoolProvider(base_url="https://outlook.example.test",
                                       api_key="k", transport=transport)
        health = provider.health()
        self.assertFalse(health["ok"])
        self.assertEqual(health["status"], 403)
        self.assertIn("浏览器 UA", health["hint"])


class TransportInjectionTests(unittest.TestCase):
    """两种注入方式都要能用：构造参数 transport= / monkeypatch request_json。"""

    def test_monkeypatched_request_json_is_used(self):
        captured = {}

        def fake_request_json(method, url, headers=None, body=None, timeout=45,
                              raw=False, transport=None):
            captured["method"] = method
            captured["url"] = url
            captured["headers"] = dict(headers or {})
            captured["body"] = body
            return {"address": "patched@imhansiy.com", "jwt": "jwt-patched", "address_id": 1}

        provider = CFTempProvider(base_url="https://mail.example.test", admin_auth="adm",
                                  prefix="aws")
        with unittest.mock.patch.object(_http, "request_json", fake_request_json):
            box = provider.acquire()
        self.assertEqual(box.email, "patched@imhansiy.com")
        self.assertTrue(captured["url"].endswith("/admin/new_address"))
        self.assertEqual(captured["headers"]["x-admin-auth"], "adm")
        self.assertNotIn("jwt-patched", repr(box))

    def test_browser_ua_default_and_override(self):
        with unittest.mock.patch.dict(os.environ, {}, clear=False):
            for key in ("MAIL_USER_AGENT", "OEP_USER_AGENT", "OUTLOOK_USER_AGENT",
                        "CFTEMP_USER_AGENT"):
                os.environ.pop(key, None)
            self.assertIn("Chrome/131", _http.browser_ua())
            os.environ["OUTLOOK_USER_AGENT"] = "Mozilla/5.0 custom-agent"
            self.assertEqual(_http.browser_ua(), "Mozilla/5.0 custom-agent")

    def test_mailbox_repr_masks_token(self):
        box = Mailbox(email="a@b.com", kind="cftemp", id="1", token="verysecretvalue")
        self.assertNotIn("verysecretvalue", repr(box))


if __name__ == "__main__":
    unittest.main(verbosity=2)
