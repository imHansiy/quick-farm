# 代理（bringyour edge）与 ERR-837 的结论

2026-12-07 实测。代理清单在本地 `proxies/bringyour.txt`（**含 token，已 gitignore，不入库**），
体检脚本 `scripts/check_bringyour_proxies.py`。

## 1. 代理池体检结果

```
python3 scripts/check_bringyour_proxies.py proxies/bringyour.txt --workers 20 --timeout 15 --retest 5
→ 可用 30/57（全部走 `https://` 即 TLS 到代理的 CONNECT；`http://` 写法多数不通）
→ 出口是各国住宅/ISP 节点：US 3、SG 2、KR/JP/HK/TW/MY/PH/IN、CZ/HU/BG/GR/MK/SK/LV/PT/ES/FR/BE/GB/UA/TR/GE/SA/CL/AU 各 1
→ **按主机名固定出口**（复测 5 条全部 STICKY），延迟 1.0–4.2s
```

`FAIL` 的都是 `curl: (52) Empty reply from server`（节点下线/限流），重跑会变。

美国的三条（`proxies/bringyour-us.txt`，按延迟排序）：

| 出口 IP | 城市 | ISP | 备注 |
| :--- | :--- | :--- | :--- |
| 68.40.160.251 | Detroit | Comcast Cable | 首选，实测注册一路走通 |
| 88.223.169.85 | Washington | Orange S.A. | 备用 |
| 77.247.126.189 | Los Angeles | Clouvider | 延迟最高 |

## 2. 结论：ERR-837 是**出口 IP** 的问题

同一套流程（`register.py` + `cloudbrowser/flows/quick_signup.py`）：

| 出口 | 结果 |
| :--- | :--- |
| KERNEL 云浏览器（机房 IP，stealth 默认 / direct） | 提交姓名即 `ERR-837`，**到不了** OTP 页（三种邮箱都一样） |
| 本地 Chromium + bringyour **美国住宅**代理 | 姓名 → `#/signup/verify-otp`（收码并校验通过）→ `signup?registrationCode=…` 建号页（设置密码成功，账号建立） |

所以此前"域名信誉"的怀疑可以排除：**出口信誉才是主因**，邮箱域名不是。

## 3. 当前唯一阻塞：Quick 试用的计费/绑卡漏斗

建号成功后回 Quick 点「Try Quick for free」，无论是否清 cookie（`--fresh-phase-b`），
AWS 都把会话送进：

```
https://signup.aws.amazon.com/billing/signup/service?app=Amazon%20Quick
```

即社区说的"不是要绑卡就是秒封"里的**绑卡闸门**（随后弹回 `us-east-1.signin.aws/platform/<tenant>` 登录）。
这不是流程缺陷：账号已建出（`accounts.json` 里有记录），卡在付款方式这一步。

下一步可试：① Quick 独立注册入口（`quick.aws.com/sn` 的 social provider 流程，不经 AWS 账号）
② 用对方提供的一次性卡/虚拟卡走完 billing ③ 直接把已建出的 AWS 账号交给 KERNEL 那侧用。

## 4. 用法

```bash
# 1) 体检代理（结果写 proxies/bringyour.check.json）
python3 scripts/check_bringyour_proxies.py proxies/bringyour.txt --workers 20 --retest 5

# 2) 用某条美国代理注册（本地 Chromium 后端，可直连裸代理 URL）
PROXY=$(python3 -c "import json;print(json.load(open('proxies/bringyour-us.txt'))[0])")
.venv-proxy/bin/python register.py --backend local --provider cftemp --domain imhansiy.com \
    --proxy "$PROXY" --env-file /home/ubuntu/projects/re-workspace/.env
```

本地后端的依赖：`python3 -m venv .venv-proxy && .venv-proxy/bin/pip install playwright && .venv-proxy/bin/python -m playwright install chromium`
（本机已装好：aarch64 Chrome for Testing 159，在 `~/.cache/ms-playwright/chromium-1255/chrome-linux-arm64/chrome`）。
