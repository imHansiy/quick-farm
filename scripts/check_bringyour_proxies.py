#!/usr/bin/env python3
"""批量体检 bringyour.com edge 代理：可用性、出口 IP、地理、延迟、稳定性。

    python3 scripts/check_bringyour_proxies.py proxies/bringyour.txt \
        [--workers 16] [--timeout 15] [--retest 5]

每条代理会用 curl 走 `-x <proxy>` 请求 ip-api（HTTP，避免目标站再套 TLS）：
先试原样的 `https://host:port`（TLS 到代理），失败再退 `http://host:port`（明文 CONNECT）。
`--retest N` 会对前 N 条**成功**的代理再打一次，看出口 IP 是否稳定。
结果写 JSON（不含任何凭据以外的信息，只含代理 URL 本身）。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

PROBE = "http://ip-api.com/json?fields=status,message,country,countryCode,regionName,city,isp,as,query"


def curl(proxy: str, target: str, timeout: float) -> tuple[int, str]:
    if not shutil.which("curl"):
        raise SystemExit("需要 curl")
    try:
        r = subprocess.run(
            ["curl", "-sS", "-x", proxy, "--max-time", str(timeout),
             "-A", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36", target],
            capture_output=True, text=True, timeout=timeout + 5)
        return r.returncode, (r.stdout or r.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "timeout"


def check_one(entry: str, timeout: float) -> dict:
    out: dict = {"proxy": entry, "ok": False}
    schemes = [entry]
    if entry.startswith("https://"):
        schemes.append("http://" + entry[len("https://"):])
    for cand in schemes:
        t0 = time.time()
        rc, body = curl(cand, PROBE, timeout)
        ms = int((time.time() - t0) * 1000)
        info: dict = {}
        try:
            info = json.loads(body)
        except ValueError:
            info = {}
        if rc == 0 and info.get("status") == "success":
            out.update({"ok": True, "scheme": cand.split("://")[0], "latency_ms": ms,
                        "ip": info.get("query"), "country": info.get("countryCode"),
                        "region": info.get("regionName"), "city": info.get("city"),
                        "isp": info.get("isp"), "as": info.get("as")})
            return out
        out["last_error"] = f"rc={rc} {body[:120]}"
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--timeout", type=float, default=15.0)
    ap.add_argument("--retest", type=int, default=5,
                    help="对前 N 条成功的代理再打一次，看出口 IP 是否稳定")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    entries = [ln.strip() for ln in Path(args.file).read_text().splitlines()
               if ln.strip() and not ln.startswith("#")]
    print(f"[check] {len(entries)} 条代理，并发 {args.workers}，单条超时 {args.timeout}s")
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(check_one, e, args.timeout): e for e in entries}
        for i, fut in enumerate(as_completed(futs), 1):
            res = fut.result()
            results.append(res)
            flag = "OK " if res.get("ok") else "FAIL"
            extra = (f"{res.get('ip')} {res.get('country')} {res.get('city')} "
                     f"{res.get('isp')} {res.get('latency_ms')}ms "
                     f"[{res.get('scheme')}]" if res.get("ok") else res.get("last_error", ""))
            print(f"[{i}/{len(entries)}] {flag} {res['proxy'].split('//')[-1][:40]}… {extra}")

    good = [r for r in results if r.get("ok")]
    print(f"\n[summary] 可用 {len(good)}/{len(entries)}")
    by_country: dict[str, int] = {}
    for r in good:
        by_country[r.get("country") or "?"] = by_country.get(r.get("country") or "?", 0) + 1
    print("[summary] 国家分布:", by_country)
    ips = {}
    for r in good:
        ips.setdefault(r.get("ip"), []).append(r["proxy"])
    print(f"[summary] 去重出口 IP：{len(ips)} 个"
          f"（{'、'.join(list(ips)[:8])}{' …' if len(ips) > 8 else ''}）")

    if args.retest and good:
        print(f"\n[retest] 对前 {min(args.retest, len(good))} 条可用代理复测稳定性")
        for r in good[:args.retest]:
            again = check_one(r["proxy"], args.timeout)
            same = again.get("ip") == r.get("ip")
            print(f"  {'STICKY' if same else 'ROTATE'} {r['proxy'].split('//')[-1][:36]}… "
                  f"{r.get('ip')} -> {again.get('ip')}")
            r["retest_ip"] = again.get("ip")
            r["sticky"] = same

    out_path = Path(args.out) if args.out else Path(args.file).with_suffix(".check.json")
    out_path.write_text(json.dumps({"checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                    "total": len(entries), "good": len(good),
                                    "results": results}, ensure_ascii=False, indent=1),
                        encoding="utf-8")
    print(f"[done] 结果写入 {out_path}")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
