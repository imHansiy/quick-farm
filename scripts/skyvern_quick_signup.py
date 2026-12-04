#!/usr/bin/env python3
"""用 Skyvern 云浏览器跑一遍 AWS Quick 注册（对照 KERNEL 的 ERR-837 结论）。

思路：Skyvern 是「自然语言驱动 + 云浏览器」，我们按步骤下发多个 task，
共享同一个 browser_session（登录态/页面上下文都在那台云浏览器上），
验证码由本仓库的 mailpool 从邮箱里取，再作为下一次 task 的输入。

    python3 scripts/skyvern_quick_signup.py --provider cftemp [--env-file .env]
                                            [--stop-at name|password|workspace]
                                            [--session <browser_session_id>]

每一步都会打印 Skyvern 的返回（URL、页面文本摘要、是否出现 ERR-837/手机号闸门），
会话默认保留，便于人工接手或继续下一步（用完请自行关闭）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time

sys.stdout.reconfigure(line_buffering=True)  # nohup 下也要实时出日志
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SKILL_SCRIPTS = Path("/home/ubuntu/projects/re-workspace/.dsh/skills/skyvern/scripts")
sys.path.insert(0, str(SKILL_SCRIPTS))

from skyvern_config import api_call  # noqa: E402

from cloudbrowser.kernel_client import load_env_into_environ  # noqa: E402
from cloudbrowser.flows import quick_signup as qs  # noqa: E402
from mailpool import assert_usable_domain, get_provider  # noqa: E402

SCHEMA = {
    "type": "object",
    "properties": {
        "url": {"type": "string", "description": "当前页面完整 URL"},
        "page_text": {"type": "string", "description": "页面可见正文摘要（前 500 字）"},
        "error_text": {"type": "string",
                       "description": "页面上的错误提示原文；没有则空字符串"},
        "step_reached": {"type": "string",
                         "description": "当前处于哪一步：email/name/otp/password/"
                                        "phone_gate/workspace/unknown"},
    },
    "required": ["url", "page_text", "step_reached"],
}


def api_retry(method: str, path: str, body: dict | None = None, *,
              attempts: int = 14, delay: float = 20.0, log=print) -> dict:
    """网关的 token 池会间歇性耗尽（402/502/503），这里退避重试。"""
    last: Exception | None = None
    for i in range(attempts):
        try:
            return api_call(method, path, body) if body is not None \
                else api_call(method, path)
        except Exception as exc:  # noqa: BLE001
            detail = str(exc)
            last = exc
            retryable = any(code in detail for code in
                            ("402", "429", "502", "503", "TOKEN_POOL_EMPTY",
                             "Payment Required"))
            log(f"[skyvern] {method} {path} 失败（{detail[:120]}），"
                f"{'重试' if retryable else '不重试'} {i + 1}/{attempts}")
            if not retryable:
                raise
            time.sleep(delay)
    raise last  # type: ignore[misc]


def run_task(url: str, prompt: str, *, session_id: str | None = None,
             max_steps: int = 12, timeout_s: int = 900, log=print) -> dict:
    body = {"url": url, "prompt": prompt, "max_steps": max_steps,
            "data_extraction_schema": SCHEMA}
    if session_id:
        body["browser_session_id"] = session_id
    created = api_retry("POST", "/v1/run/tasks", body, log=log)
    run_id = created.get("run_id") or created.get("task_run_id")
    log(f"[skyvern] run_id={run_id} session={session_id or '-'}")
    deadline = time.time() + timeout_s
    run: dict = {}
    while time.time() < deadline:
        time.sleep(10)
        try:
            run = api_retry("GET", f"/v1/runs/{run_id}", attempts=3, delay=15,
                             log=log)
        except Exception as exc:  # noqa: BLE001
            log(f"[skyvern] 轮询失败：{str(exc)[:120]}")
            continue
        status = run.get("status")
        if status in ("completed", "failed", "terminated", "cancelled"):
            log(f"[skyvern] status={status} steps={run.get('step_count')}")
            break
    else:
        log("[skyvern] 轮询超时，run 仍在跑")
    return run


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="cftemp")
    ap.add_argument("--env-file", default="/home/ubuntu/projects/re-workspace/.env")
    ap.add_argument("--domain", default=None, help="CF 临时邮箱域名（建议自有域名）")
    ap.add_argument("--session", default=None, help="复用已存在的 Skyvern 会话")
    ap.add_argument("--max-steps", type=int, default=12)
    args = ap.parse_args()

    load_env_into_environ(args.env_file)
    mail = get_provider(args.provider)
    if args.domain and args.provider == "cftemp":
        box = mail.acquire(domain=args.domain)
    else:
        box = mail.acquire()
    assert_usable_domain(box.email)
    name, password = "Chris Park", "Qf!Skyvern2026x"
    print(f"[mail] {box.email}")

    session_id = args.session
    try:
        if not session_id:
            sess = api_retry("POST", "/v1/browser_sessions", {})
            session_id = sess.get("browser_session_id") or sess.get("session_id")
            print(f"[skyvern] browser_session={session_id}")
        step1 = run_task(
            qs.SIGNUP_URL,
            f"这是 AWS 的注册页。请依次做："
            f"1) 在 Email 输入框里填入 {box.email}；"
            f"2) 点击 'Continue with email' 按钮；"
            f"3) 如果出现 'Enter your name' 页面，在 Name 输入框填入 '{name}'，"
            f"   然后点击 Continue 按钮；"
            f"4) 看到验证码输入框（6 位数字）或手机号/信用卡验证字段就停下，"
            f"   绝对不要填写手机号、信用卡或验证码。"
            f"最后返回：当前 URL、页面可见文字摘要、以及页面上出现的任何错误提示原文。",
            session_id=session_id, max_steps=args.max_steps)
        print("[step1 output]", json.dumps(step1.get("output"), ensure_ascii=False)[:1200])
        text = json.dumps(step1.get("output"), ensure_ascii=False).lower()
        if "err-837" in text:
            print("[verdict] Skyvern 环境同样触发 ERR-837")
        elif "otp" in text or "code" in text or "verify" in text:
            print("[verdict] Skyvern 通过了姓名步，进入验证码环节（KERNEL 做不到）")
        return 0
    finally:
        print(f"[keep] Skyvern 会话保留：{session_id}")
        try:
            mail.release(box, ok=False, detail="skyvern-probe")
        except Exception as exc:
            print(f"[mail] release 失败：{exc}")


if __name__ == "__main__":
    sys.exit(main())
