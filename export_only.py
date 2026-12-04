#!/usr/bin/env python3
"""【未移植】旧的本地 Playwright 版凭证导出工具。

上游实现依赖本地 Playwright 的 `ctx.route()` 拦截 `http://localhost:18080/**`
回环回调来抓 OAuth code。云浏览器里那个回环地址是**浏览器 VM 自己的 localhost**，
拦截方式与坐标一样不再适用，所以这里没有直接搬过来，需要另做一版：

    * 用页面地址栏观测（`CloudBrowser.info()['url']`）轮询 `?code=` 回调；
    * 或在云浏览器 VM 里跑一个临时 HTTP 服务当回调端点（`exec_process`）。

在此之前，导出的替代路径是：
    1) 用 `register.py` 把号注册出来（凭证落 accounts.json）；
    2) 用网关自己的 OAuth 导入（例如 kuk-888/aws-quick2api 的「2 步 OAuth PKCE 网页授权」
       或 Trash-Makers/awsquick-2api 的「手动导入」），在浏览器里粘贴回调地址即可。

本文件保留为占位，避免被误当成可用工具。详见 docs/ROADMAP.md。
"""
from __future__ import annotations

import sys

MESSAGE = """export_only.py 尚未移植到云浏览器版。

请改用：
  1) python3 register.py --provider <cftemp|outlook>     # 注册并记录账号
  2) 用你的 Quick 网关做 OAuth 导入（网页授权 / 粘贴回调地址）
详见 docs/ROADMAP.md 与 docs/CLOUDBROWSER.md。"""

if __name__ == "__main__":
    print(MESSAGE, file=sys.stderr)
    sys.exit(2)
