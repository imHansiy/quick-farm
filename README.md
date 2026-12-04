# Quick Farm

> ## ⚠️ 本仓库是改造版：**KERNEL 云浏览器 + 双邮箱通道**（fork of `gangsta1658-coder/quick-farm`）
>
> 与原版的区别（详见 [`docs/CLOUDBROWSER.md`](docs/CLOUDBROWSER.md) 与 [`docs/KNOWN-PITFALLS.md`](docs/KNOWN-PITFALLS.md)）：
>
> | 层 | 原版 | 本仓库 |
> | :--- | :--- | :--- |
> | 浏览器 | 本地 Playwright 启动 Chromium（要装浏览器、要 x86 桌面环境） | **KERNEL 云浏览器**（`cloudbrowser/`）：会话在云上，本机零浏览器依赖；控制面走浏览器 VM 内的 REPL helper，不下载 Chromium、不开本地 CDP |
> | 邮箱 | `outlook_mail.py`（Outlook Graph/IMAP XOAUTH2 + URL 接码） | **`mailpool/` 双通道**：CF 临时邮箱（自托管 cloudflare_temp_email，admin API）+ Outlook 池（`/api/external/*` 项目池领号）；取号前先过域名策略，公共临时域名（AWS 必拒 ERR-837）直接拦掉 |
> | 流程 | 单阶段：落地页 → 免费试用 → 邮箱 → …… | **两阶段**，把 2026-11-27 起的手机号闸门绕开：① 先走 Create account（builderId）建号，**填完密码就离开**；② 再回 Quick 点免费试用，已登录态直接进工作区 |
> | 输入 | `fill()` / `press_sequentially` | REPL `fillInput`（物理按键 + input 事件，React 受控输入才认）→ 原生 setter 派发事件 → `insertText` 三级兜底，每次回读校验 |
> | 点击 | `locator.click()` 真实鼠标 | 页面内定位打标记 → REPL `browser.click('[data-qf-target]')`（**不用坐标**：KERNEL 的 `computer/click_mouse` 是窗口坐标，含约 87px 工具栏偏移，和视口坐标混用会点偏） |
>
> 快速开始：
>
> ```bash
> cp bot.env.example bot.env && $EDITOR bot.env      # 填 KERNEL_API_KEY / CFTEMP_* 或 OEP_*
> set -a; . ./bot.env; set +a
> python3 register.py --dry-run                      # 只验链路：云浏览器 → 注册页邮箱框
> python3 register.py --provider cftemp              # 自动取 CF 临时邮箱注册
> python3 register.py --provider outlook             # 从 Outlook 池领号注册
> python3 scripts/smoke_browser.py --aws --signup-dry # 云浏览器链路冒烟
> python3 scripts/smoke_mail.py --provider all       # 两条邮箱通道只读冒烟
> ```
>
> 实测状态（2026-12-04）：云浏览器链路、双邮箱通道、流程到「提交姓名」全部跑通；
> **AWS 侧在提交姓名后返回 ERR-837**（见下方「已知阻塞」），三种邮箱（公共临时域、
> 自托管 CF 临时邮箱域、真实 `outlook.com`）与两种出口（KERNEL stealth 默认、
> direct）都复现，因此判断为 AWS 侧的信誉/风控判定，而不是本仓库的流程缺陷。
> 详见 [`docs/KNOWN-PITFALLS.md`](docs/KNOWN-PITFALLS.md) §2 与
> [`docs/ROADMAP.md`](docs/ROADMAP.md)。

AWS Quick（Amazon Quick）账号自动注册与本地 OAuth 凭证导出控制台（FastAPI 后端 + Next.js 前端 + Playwright）。

## 已知阻塞（2026-12-04 实测）

| 现象 | 复现 | 结论 |
| :--- | :--- | :--- |
| `ERR-837 - Sorry, there was an error processing your request` 出现在**提交姓名**之后 | `007666.xyz`、`edu.007666.xyz`、`imhansiy.com`（CF 临时邮箱部署默认域）、`GeneSmith4982@outlook.com`（真实 Outlook） | 邮箱域名不是唯一变量：真实 `outlook.com` 同样被拒；换出口（stealth 默认 → direct）也无变化 |
| 未到密码页、未产生任何账号 | 每次都在姓名步被拦，流程自身**正确识别并停手**（`status=failed:err_837`，会话/截图留证） | 需要补的不是流程，而是**信誉更好的邮箱域 + 住宅/ISP 出口**两件事 |

下一步（详见 [`docs/ROADMAP.md`](docs/ROADMAP.md)）：① 自有信誉域（如 `hansiy.net`）加进 CF 临时邮箱部署（worker `DOMAINS` + MX/Email Routing），
或直接在自有域上做 catch-all → Worker；② 给 KERNEL 会话接住宅/ISP 代理（需在 KERNEL 账号级注册代理资源，网关池无法跨账号引用）；
③ 试 `gpu: true` 会话消除无 WebGL 的指纹差异；④ 用 **Skyvern 云浏览器**再跑一遍做对照实验
（脚本已就绪：`python3 scripts/skyvern_quick_signup.py`，当前阻塞在 Skyvern 账户额度——
网关读接口 200，但建会话/跑任务返回 `402`→`503 SKYVERN_TOKEN_POOL_EMPTY`，见
[`docs/SKYVERN-PROBE.md`](docs/SKYVERN-PROBE.md)）。


## 这是什么 / 产物

这是一个批量注册、批量养 AWS Quick 账号的“养号农场”（account farm）。你给它一批邮箱（Outlook 邮箱或接码 URL）和可选的代理，它自动把每个邮箱注册成一个 Quick 账号。

跑完之后得到的产物是：

- **一批注册好的 Quick 账号**：每个账号的邮箱和密码记在本地 `accounts.json` 里，控制台总览页能看到谁注册了、谁还没注册。
- **每个账号一份 OAuth 凭证 JSON**：含登录 Quick 所需的凭证（`client_id` / `refresh_token` 等），点「导出 JSON」即可下载，格式可直接导入 quick2api 这类网关当号池用。
- **账号复验**：`login_check.py` 能拿 `accounts.json` 里的账号重新登录一次，确认号还能正常进工作区。
- **每个账号每月 10 小时 Opus 5.5 用量**：每多注册一个账号，就多一份每月 10 小时的 Opus 5.5（quick-smart）用量，号越多，总时长越多。

注意它本身不是 API 网关，不提供 Quick 对话服务，只负责把号注册出来、把凭证导出来；号怎么用（进哪个网关、跑什么模型）由网关那边决定。

## Quick 账号是什么

AWS Quick（2026 年 11 月 9 日前叫 Amazon Quick）是亚马逊的 AI 工作空间：内置 AI 助手/智能体，能帮你查资料、做分析、跨应用干活，还能做 BI 报表；桌面、手机、浏览器都能用，也能接 Slack、Microsoft 365 这类应用。

- **个人版免费**：分 Free / Plus / Max 三档，个人版用邮箱就能注册，不需要 AWS 账号、不需要绑卡。本项目注册的就是个人版免费账号。
- **每个账号每月 10 小时 Opus 5.5 用量**：也就是前面说的“一个账号 = 10 小时”，走的是 quick-smart 这条线；单号每月只有 10 小时，所以才要批量注册、多号叠加。
- **官方用法和网关用法**：官方是把它当工作助手用；把凭证导出来接进 quick2api 这类网关后，也能当模型接口用。

## 功能特性

- **全自动注册**：Playwright 驱动完成落地页 → 邮箱 → 姓名 → 自动收验证码 → 设密码 → 工作区引导。
- **多方式邮箱导入与接码**：
  - `邮箱----密码----client_id----refresh_token`（或 `邮箱----client_id----refresh_token`）：自动识别 Microsoft Graph（`Mail.Read`）与 IMAP XOAUTH2（`outlook.office365.com` / `outlook.live.com`），支持刷新令牌自动轮换落盘。
  - `邮箱----接码URL`（或 `邮箱----密码----接码URL`）：兼容 JSON 数组、包裹对象、单条验证码 JSON 与纯文本/HTML 响应。
  - 控制台内置「接验证码」收件箱面板，支持直接查看最近邮件与一键复制 6 位验证码。
- **代理管理与指纹对齐**：
  - 设置页配置代理 URL（支持 `http://user:pass@host:port`、`http://host:port`、`socks5://...`，留空直连），支持 `{rand}` 占位符为每个账号自动生成独立 8 位随机会话 ID。
  - 支持一键「测试连通性」（探测出口 IP 与延迟），自动根据代理出口 IP 匹配浏览器 `timezone_id` 与系统一致的 UA/屏幕指纹。
  - 注册页「走代理」开关开启时，启动前自动校验是否已保存有效代理 URL。
- **本地 OAuth 导出**：内置 PKCE OAuth 客户端（`server/oauth_local.py`），在本地后端直接完成登录与授权回调换取凭证 JSON，无需依赖外部网关。

## 目录结构

```text
quick-farm/
├── register.py          # Playwright 注册主脚本
├── outlook_mail.py      # Outlook (Graph / IMAP XOAUTH2) 与 URL 接码核心模块
├── outlook_auth.py      # Outlook 设备码授权 / 凭据导入 CLI
├── export_only.py       # 已有账号命令行导出工具
├── login_check.py       # 账号登录复验工具
├── requirements.txt     # Python 依赖
├── server/
│   ├── app.py           # FastAPI 控制 API
│   ├── config_store.py  # 配置管理（首次启动自动生成 server/config.json）
│   ├── config.example.json
│   ├── export_service.py
│   ├── mail_adapters.py
│   ├── oauth_local.py
│   └── run.sh
└── web/                 # Next.js 控制台
```

## 快速开始

### 1. 启动后端

需要 Python 3.11+。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 安装全量 Chromium（推荐完整 Chromium 而非仅 headless shell）
python3 -m playwright install chromium
# Linux 服务器如需补全系统依赖：
# python3 -m playwright install-deps chromium

sh server/run.sh
```

首次启动会自动生成 `server/config.json`（权限 `600`）并随机生成 `admin_token`，打开文件查看令牌用于登录控制台。

### 2. 启动前端

需要 Node.js 20+。

```bash
cd web
npm ci
npm run build
npm run start
```

开发模式可用 `npm run dev`。默认通过 `next.config.ts` 将 `/backend/*` 转发到 `http://127.0.0.1:8790`（可通过环境变量 `BACKEND_URL` 修改）；生产环境也可使用 Nginx 反代 `/` → `127.0.0.1:3000`、`/backend/` → `127.0.0.1:8790/`。

### 3. 浏览器访问

打开 `http://127.0.0.1:3000`，输入 `server/config.json` 中的 `admin_token` 即可进入控制台：

1. 在 **「总览 → 导入邮箱」** 或 **「设置」** 粘贴导入邮箱（支持批量每行一条）。
2. 如需代理，在 **「设置 → 代理与节奏」** 填入代理 URL，点「测试连通性」验证通过后点「保存设置」。
3. 在 **「注册」** 勾选邮箱并开始任务；完成后可在 **「总览」** 点击「导出 JSON」下载凭证。

## 安全提醒

- `accounts.json`、`outlook-tokens.json`、`server/config.json`、`keys/` 均包含敏感凭据，已在 `.gitignore` 中排除，切勿提交到公开仓库。
- 导出的 OAuth refresh token 为一次性轮换令牌，请勿在多个实例中同时刷新同一份凭证。
