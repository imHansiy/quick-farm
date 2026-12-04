# 云浏览器控制面说明（KERNEL）

本文面向 quick-farm 的使用者与维护者，说明**改造后注册链路为什么跑在 KERNEL 云浏览器上**、
控制面怎么选、会话怎么管、成本与并发怎么控制，以及需要时怎么切回本地 Playwright 调试。

- 最后核验日期：2026-12-04（Asia/Shanghai）
- 相关文档：[KNOWN-PITFALLS.md](KNOWN-PITFALLS.md)（注册环节坑清单）
- 配置变量一律用占位符（`KERNEL_BASE_URL` / `KERNEL_API_KEY`）；**本文不包含任何真实 key、网关地址或 session id**

---

## 1. 为什么用云浏览器替代本地 Playwright

| 维度 | 本地 Playwright（旧路径） | KERNEL 云浏览器（新路径） |
| :--- | :--- | :--- |
| 浏览器本体 | 需要本机装 Chromium（数百 MB）与系统依赖 | 云端镜像自带 Chromium，本机零依赖 |
| 出口 IP | 取决于本机 / 本机代理 | 会话级绑定代理；stealth 模式默认走 ISP 出口 |
| 环境一致性 | 自己拼 UA / 时区 / 视口，容易拼出不一致 | 镜像已调好默认视口与 UA；不要手改 |
| 运行环境 | 要么有桌面，要么 headless（headless 本身是信号） | 无桌面 VPS 也能跑 headful 会话 |
| 反检测 | 需要自己关 `--enable-automation`、注入 init script 等 | 默认反检测配置 + Patchright；stealth 再叠加 ISP 代理与打码器 |
| 人机验证 | 只能人工或自己接打码 | stealth 自带 CAPTCHA 求解器，也可 BYO 打码 |
| 进程隔离 | 本机浏览器崩了影响其他任务 | 一个会话一个隔离 VM；崩了只损失该会话的页面内存 |
| 取证 | 本地截图、本地代理抓包 | 截图、会话录像（headful）、网络/控制台 telemetry 都在服务端 |
| 失败形态 | 本机资源耗尽、装不上依赖 | 会话级崩溃 / 页签 OOM，cookie 与会话状态仍保留 |

一句话：本地 Playwright 把「浏览器能不能跑、像不像真人」这两件事留给使用者的机器；
云浏览器把这两件事挪到**始终在线、环境固定、可批量创建**的一侧，注册这种强风控场景更稳。

参考：[KERNEL Stealth 概览](https://www.kernel.sh/docs/browsers/bot-detection/overview.md)（检测维度与推荐实践）、
[Computer Controls](https://www.kernel.sh/docs/browsers/computer-controls.md)（无 CDP 指纹、OS 级输入）。

---

## 2. 架构分层

```
                      ┌──────────────────────────────────────────┐
   mailpool/  ──────► │  cloudbrowser/flows/quick_signup.py      │  ← 流程编排（步骤顺序/闸门/判定）
   取地址 + 收码       │    PHASE A 建 Builder ID                  │
                      │    PHASE B 走 Quick 免费试用              │
                      └───────────────┬──────────────────────────┘
                                      │ 只调页面级 API
                      ┌───────────────▼──────────────────────────┐
                      │  cloudbrowser/driver.py                   │  ← 驱动层（CloudBrowser）
                      │    goto/click/set_input/wait_*/screenshot │
                      └───────────────┬──────────────────────────┘
                                      │ REST + REPL
                      ┌───────────────▼──────────────────────────┐
                      │  cloudbrowser/kernel_client.py            │  ← 客户端层（KernelClient）
                      │    会话增删查 / repl / execute / 截图     │
                      └───────────────┬──────────────────────────┘
                                      │ HTTPS（可经网关）
                      ┌───────────────▼──────────────────────────┐
                      │  KERNEL 控制面 → 云端浏览器 VM（Chromium） │
                      └──────────────────────────────────────────┘

  运维侧（在流程之外）：代理池、节奏与并发、额度账本、失败号隔离、会话清扫
```

**边界纪律**：页码知识（哪一页该点哪个按钮）只写在流程层；
浏览器操作细节（怎么输入、怎么回读）只写在驱动层；
HTTP 与网关适配只写在客户端层；调度策略只在运维侧。跨层塞逻辑是后续维护的主要成本来源。

---

## 3. 控制面选择

| 控制面 | 是什么 | 状态 | 何时用 | 代价 |
| :--- | :--- | :--- | :--- | :--- |
| **Browser REPL** | 浏览器 VM 内常驻 Node 运行时 + `browser.*` helper（`gotoUrl` / `click` / `fillInput` / `typeText` / `waitForElement` / `captureScreenshot` …） | 顶层绑定、闭包、定时器跨调用存活；**超时或崩溃会销毁 REPL** | **本项目默认**：需要分步编排、要复用 helper、要跨调用保存状态 | JS only；单次调用别塞太长 |
| **Playwright execute** | 在浏览器 VM 里跑一段 Playwright/TS 代码，`page/context/browser` 在作用域内 | **每次调用全新上下文**，无状态 | 一次性动作、独立校验、批量读取（如一次性抽 cookie / 读标题） | 不能跨调用保留状态；要自己重建立前置条件 |
| **Computer controls** | OS 级鼠标 / 键盘 / 截图（无 CDP） | 无 CDP 指纹，鼠标走贝塞尔曲线，可开人形键入与模拟打错 | 强风控站点、canvas / 原生弹窗、选择器点不动时 | 每步慢；坐标需要自己对 |
| **CDP（自建 Playwright/Puppeteer 连过来）** | 用现有代码库通过 websocket 连会话 | 需要隧道 URL + 鉴权头 | 已有大量 Playwright 代码要复用 | **额外暴露 CDP 协议指纹**；多一跳网络 |
| **WebDriver BiDi** | W3C 标准协议 | 网关下不提供 | 需要标准协议时 | 客户端生态小 |
| **WebMCP** | 站点自己注册的结构化工具 | 仅站点支持时可用 | 站点提供工具 | 通用性差，注册流程用不上 |

**选择规则（本项目）**

1. 默认 REPL：分步执行、状态留存、helper 复用；驱动层的每个页面方法最终都落到 REPL helper。
2. 需要 page 级复杂查询时用 `js(...)`（在页面里求值），必要时才退到 `backend='execute'`。
3. 在强风控站点上始终避免 CDP：优先 execute 或 computer controls（官方明确建议）。
4. 每加一个控制面，都要在驱动层留一个统一入口，不要让流程层直接拼远端代码。

参考：[Playwright Execution](https://www.kernel.sh/docs/browsers/playwright-execution.md)、
[Browser REPL](https://www.kernel.sh/docs/browsers/repl.md)。

---

## 4. 会话生命周期与清理

### 4.1 生命周期

```
create ──► start（可选 start_url / proxy / profile）
   │            │
   │            ├─ REPL 分步操作（goto / click / set_input / wait_for / screenshot …）
   │            ├─ （可选）execute 做一次性校验
   │            └─ （可选）curl 用浏览器网络栈复放请求
   │
   └──► 显式 delete（上下文管理器退出 / try-finally）
                │
                └─ 兜底：idle 超时（创建时的 timeout_seconds）自动销毁
```

关键语义：

| 项 | 说明 |
| :--- | :--- |
| 会话按**在线时长**计费 | 忘了删就一直算钱，显式 `delete` 是硬要求 |
| idle 超时是兜底不是替代 | 默认按创建时给的 `timeout_seconds`，崩溃的脚本靠它兜底；但正常路径仍要显式删 |
| 删除失败不致命 | 会在日志里留下记录，会话仍有超时兜底 |
| profile 复用 | 需要跨会话保留登录态时用 profile（+ `save_changes`），登录一次后续免登录；但**一个号一个 profile**，别混用 |
| 一个号一个会话 | 号 ↔ 会话 ↔ 出口 一一对应，关系落盘，便于失败归因 |
| 页面崩溃 ≠ 会话崩溃 | 页签 OOM 会丢页内内存（JS 状态、sessionStorage、在途请求），cookie / 登录态仍在；重新导航即可，但**写操作要先确认是否已经生效**再重放 |

### 4.2 清理责任

| 角色 | 责任 |
| :--- | :--- |
| 驱动层 | `with CloudBrowser(...)` 或 `try/finally` 保证 `close()` |
| 客户端层 | 删除失败只记录不抛出（会话有超时兜底） |
| 运维侧 | 定时清扫：列出活跃会话，回收超过阈值仍无人认领的；号完成后立刻删 |

---

## 5. 并发与成本

| 项 | 注意事项 |
| :--- | :--- |
| 计费 | 会话按 uptime 计费：并发越高、挂得越久越贵。**注册任务的合理并发是 1–2** |
| 创建速率 | 创建接口有速率限制；高频短任务用浏览器池（pool）摊掉冷启动 |
| 浏览器内并发 | 一个浏览器最多 8 个命名 executor（默认 executor 不计），各自一个标签页、可并行；用完要删 |
| REPL 并发 | 同一浏览器上的 REPL 调用是**串行**的，别指望它并行 |
| 单次调用时长 | `timeout_sec`（远端执行上限 300 秒）与 `timeout_seconds`（会话 idle 超时）是两回事，别混 |
| 计划门槛 | `region`、`gpu`、Web Bot Auth 属于高阶套餐；403 先读错误体，不要盲改请求 |
| 失败隔离 | 被风控判定过的「出口 + 指纹」整组退场，不要只换邮箱硬重试（见 KNOWN-PITFALLS P4） |

---

## 6. 配置变量（占位符）

凭据只从**环境变量或项目 `.env`** 读取，绝不硬编码、绝不打印。

```bash
# --- 基本连接（二选一：网关 或 直连上游）---
# 网关部署（多账号代理）：把网关地址与网关 key 填在这里
KERNEL_BASE_URL=https://<gateway-host>/api/proxy/kernel
KERNEL_API_KEY=<gateway-key>

# 直连上游（默认 https://api.onkernel.com）
# KERNEL_BASE_URL=https://api.onkernel.com
# KERNEL_API_KEY=<dashboard-key>

# --- 可选 ---
KERNEL_AUTH_MODE=bearer          # bearer（默认）| x-api-key
KERNEL_PROJECT=<project-scope>   # 只用一个 project 时填
KERNEL_CDP_URL_TEMPLATE=         # 需要自定义 CDP 隧道时填，含 {session_id} / {base_url}
KERNEL_ENV_FILE=                 # .env 在非标准位置时指向它
```

| 变量 | 作用 | 备注 |
| :--- | :--- | :--- |
| `KERNEL_BASE_URL` | 控制面根地址 | 含 `/api/proxy/` 段即按网关处理 |
| `KERNEL_API_KEY` | 鉴权 key | 网关 key 与上游 key 前缀不同，客户端自动识别 |
| `KERNEL_AUTH_MODE` | 鉴权方式 | 网关两种都收；默认 bearer（CDP 握手也能用） |
| `KERNEL_PROJECT` | 资源归属 project | 不填即组织默认 |
| `KERNEL_CDP_URL_TEMPLATE` | 覆盖 CDP URL 推导 | 网关下一般不需要 |

> 占位符规则与 `KERNEL_*` 一致：`YOUR_KEY`、`PLACEHOLDER`、`changeme`、`xxx`、空值一律按「未配置」处理。

---

## 7. CLI 用法

skill 自带纯标准库 CLI（不需要装 SDK）：

```bash
KB=/home/ubuntu/projects/re-workspace/.dsh/skills/kernel-cloud-browser/scripts/kernel_browser.py

# 0. 先自检：解析到的配置 + 建/删一个会话的冒烟测试
python3 $KB env
python3 $KB check --browser

# 1. 建会话（stealth 走 ISP 出口 + 自带打码器；headful 才支持 live view 与 replay）
python3 $KB create --stealth --timeout 1800 --name qf-demo
#   → 输出 session_id

# 2. REPL 分步操作（推荐：helper 定义一次，跨调用复用）
python3 $KB repl <SESSION_ID> --code 'await gotoUrl("https://aws.amazon.com/quick/"); repl.write(await pageInfo());'

# 3. 一次性执行（无状态；每次都是全新上下文）
python3 $KB exec <SESSION_ID> --code 'await page.goto("https://example.com"); return await page.title();'

# 4. 截图取证
python3 $KB screenshot <SESSION_ID> --out debug/step1.png

# 5. 轮询截图（网关下没有 live view，用它代替）
python3 $KB watch <SESSION_ID> --interval 2 --count 5 --out-dir frames

# 6. 用浏览器网络栈发请求（复用会话的 TLS 指纹 / cookie / 出口）
python3 $KB curl <SESSION_ID> https://example.com/api

# 7. 打印 CDP 隧道 URL + 鉴权头 + Playwright 片段
python3 $KB cdp <SESSION_ID> --snippet

# 8. 用完必删
python3 $KB delete <SESSION_ID>

# 一把梭：建 → 执行 → 删
python3 $KB run --stealth --code 'await page.goto("https://example.com"); return await page.title();'
```

Python 侧（项目内驱动层封装）：

```python
from cloudbrowser.driver import CloudBrowser

with CloudBrowser(name="qf-demo", stealth=True, proxy="http://user:pass@host:port") as browser:
    browser.goto("https://aws.amazon.com/quick/")
    browser.dismiss_cookie_banner()
    print(browser.title(), browser.url())
    browser.screenshot("debug/quick-landing.png")
# 退出即删除会话
```

### 7.1 DSH 侧路径与 `.pi` 路径的对应关系

| Pi 侧（`.pi`） | DSH 侧（`.dsh`） | 生效方式 |
| :--- | :--- | :--- |
| `/home/ubuntu/projects/re-workspace/.pi/skills/kernel-cloud-browser/` | `/home/ubuntu/projects/re-workspace/.dsh/skills/kernel-cloud-browser/` | DSH 自动扫描 `<projectRoot>/.dsh/skills`（优先级 100），**不需要安装** |
| `<repo>/.pi/skills/<name>/` | `<repo>/.dsh/skills/<name>/` | 由 `/home/ubuntu/projects/re-workspace/scripts/sync-dsh-skills.sh` 幂等重建：清空后复制，并把文档/脚本里的 `<repo>/.pi/skills/…` 改写成 `.dsh/skills/…` |

约定与注意：

- `.dsh/skills` 是 `.pi/skills` 的**镜像**：不要把 DSH 独占的 skill 放在 `.dsh/skills` 里，下一次同步会删掉。
- 两个路径下的内容是同一份 skill；文档里出现 `<repo-root>/.pi/skills/...` 时，DSH 会话中把前缀换成 `.dsh/skills/...`。
- `$KB` 用绝对路径最省事；用相对路径时注意当前工作目录（skill 的 `SKILL.md` 说明基于仓库根解析相对路径）。
- 凭据来自仓库根 `.env`（或环境变量），CLI 会自动向上找到它；不要把 key 写进命令、脚本或文档。

参考：[KERNEL CLI 参考](https://www.kernel.sh/docs/reference/cli.md)、
本机 skill：[`kernel-cloud-browser/SKILL.md`](/home/ubuntu/projects/re-workspace/.dsh/skills/kernel-cloud-browser/SKILL.md)
（网关行为表、已验证的坑、`env` / `check --browser` 自检）。

---

## 8. 与邮箱层（`mailpool/`）的接口

注册流程不自己取邮箱，只消费邮箱层给的地址与验证码：

```python
# 邮箱层负责：域名准入 → 取地址 → 收码 → 标记结果
box = mailpool.acquire()                 # 返回可用地址；公共临时邮箱域名在这里就被拦掉
# ... 流程里需要验证码时
code = mailpool.wait_code(box, after_ts) # 轮询收件箱抽 6 位码
mailpool.mark(box, status="registered")  # 成功 / 失败 / 闸门未过，都写回，避免复用脏地址
```

| 约定 | 说明 |
| :--- | :--- |
| 域名准入 | 公共一次性邮箱域名在 `acquire()` 之前就被拒（AWS 会回 `ERR-837`），见 KNOWN-PITFALLS P2 |
| 取到码的时点 | 从「开始提交邮箱」的时间戳往后找，避免抓到上一轮的旧码 |
| 码可能落在垃圾箱 | 收信查询要覆盖 junk / 全部文件夹 |
| 池空不是故障 | Outlook 池返回「无可领邮箱」是正常状态，退避重试而不是报错退出 |
| 账号密码不归邮箱层 | 密码属于账号状态，随注册记录存储（mode 600） |

---

## 9. 常见故障速查

| 症状 | 先查什么 | 对应坑 |
| :--- | :--- | :--- |
| 401 / 403 | key 是否配置（`env` 子命令看解析结果）、鉴权方式、是否被网关 WAF 拦（UA） | KNOWN-PITFALLS P10 |
| 连不上 CDP | 是否用了隧道 URL + 鉴权头；不要直接用返回值里的 host | P10 |
| 看不到实时画面 | 网关下没有 live view；用 `watch` 轮询截图，或建 headful 会话 | P10 |
| replay 拿不到 | 会话是不是 headless；replay 需要 headful | P10 |
| 远端代码报错 | `success` / `error` / `stderr`，别把「没有 result」当成返回了 undefined | P11 |
| 分步流程状态丢了 | 上一次调用是不是超时了（超时销毁 REPL） | P11 |
| 账单一直在涨 | 有没有漏删会话；有没有一号多会话 | P12 |
| 操作结果不确定（写超时） | 不重放，先查目标状态 | P10 / P12 |
| 注册卡在某一步 | 先看是哪一类页面：闸门 / 验证码 / 输入被吃 / 提交被弹回 | P1 / P3 / P7 / P8 |

---

## 10. 怎么切回本地 Playwright 调试

### 10.1 当前仓库状态

改造是**新增路径**而不是替换已有文件：仓库里原来的本地 Playwright 实现仍在
（`register.py`、`login_check.py`、`export_only.py`、`outlook_mail.py`），
云浏览器路径是新增的 `cloudbrowser/`（`kernel_client.py` / `driver.py` / `flows/quick_signup.py`）。
两条路径都消费同一套邮箱与账号记录，互不依赖。

| | 本地 Playwright（`register.py` 等） | 云浏览器（`cloudbrowser/`） |
| :--- | :--- | :--- |
| 启动方式 | `python3 register.py <email>` + `bot.env` | `CloudBrowser(...)` + `flows.quick_signup.register(...)` |
| 浏览器来源 | 本机 `~/.cache/ms-playwright/...` 的 Chromium | 云端镜像 |
| 出口 | `QUICK_BOT_PROXY`（本机直连或代理） | 会话级 `proxy=` / stealth 默认出口 |
| 环境拼装 | 自己拼 UA / 视口 / 时区 / init script | 镜像默认；不要手改 |
| 有头/无头 | `--headful` 决定 | 创建参数 `headless=`（默认 False） |
| 需要的东西 | 本机 Chromium + 系统依赖 + 可显示环境（要截图调试时） | 只要网络与 key |
| 适合 | 本机调流程、逐步调试、看本地抓包 | 量产注册、无桌面 VPS、强风控站点 |
| 不共享 | 页面操作代码不共享（一个用本地 Playwright API，一个走远端 REPL helper） | 同上 |

因此：**调页面细节时用本地 Playwright 更顺手，跑量时必须走云浏览器。**

### 10.2 建议的切换收口

给两条路径一个统一开关（约定项，以实际实现为准；落在调度/入口层，不进流程层）：

```bash
# 选择注册后端：local（本机 Playwright）| kernel（云浏览器，默认）
QUICK_BROWSER_BACKEND=kernel

# 本地后端才需要
QUICK_BOT_PROXY=http://user:pass@host:port
QUICK_BOT_EXE=          # 留空用 playwright 自带 chromium

# 云浏览器后端才需要（见 §6）
KERNEL_BASE_URL=...
KERNEL_API_KEY=...
```

### 10.3 本地侧自查步骤

```bash
# 1. 本机浏览器是否装好
python3 -m playwright install chromium
python3 -m playwright install-deps chromium     # 服务器缺少系统依赖时

# 2. 单账号试跑（有头模式便于观察）
python3 register.py <EMAIL> --headful

# 3. 复验已注册账号是否还能进工作区
python3 login_check.py <EMAIL>

# 4. 只导出已有账号的凭证
python3 export_only.py <EMAIL>
```

### 10.4 云侧自查步骤

```bash
KB=/home/ubuntu/projects/re-workspace/.dsh/skills/kernel-cloud-browser/scripts/kernel_browser.py
python3 $KB env                 # 看解析到的 base_url / auth mode（不会打印 key）
python3 $KB check --browser     # 建会话 → 冒烟 → 删会话
```

### 10.5 两条路径的差异清单（写脚本时最容易踩的）

| 差异点 | 本地 Playwright | 云浏览器 |
| :--- | :--- | :--- |
| 状态 | 一个进程里全程持有 `page` | 跨调用状态只在 REPL；execute 无状态 |
| 超时 | 超时抛异常，进程还在 | **超时销毁 REPL 及其全部顶层状态** |
| 会话 | 浏览器进程退出即结束 | 云端会话可能仍活着，**必须显式删** |
| 输入 | 需要自己用键盘事件 + 回读校验 | 驱动层已封 `set_input()`（内置回读重试） |
| 指纹 | 自己注入 init script 抵消自动化痕迹 | 镜像 + stealth 负责，**不要再自己注入** |
| 失败处理 | 页签崩溃 = 全流程重来 | 页签崩溃可重新导航，cookie / 登录态仍在 |
| 调试手段 | 本机 devtools、本地 trace | 截图 / watch 轮询 / headful replay / telemetry |

---

## 11. 相关文档与来源

| 文档 | 用途 |
| :--- | :--- |
| [KERNEL 文档首页](https://www.kernel.sh/docs) · [agent index](https://www.kernel.sh/docs/llms.txt) | 全量文档索引 |
| [Playwright Execution](https://www.kernel.sh/docs/browsers/playwright-execution.md) | 无状态执行、executor、超时与崩溃语义 |
| [Browser REPL](https://www.kernel.sh/docs/browsers/repl.md) | 持久状态、helper 清单、生命周期表 |
| [Computer Controls](https://www.kernel.sh/docs/browsers/computer-controls.md) | OS 级输入、无 CDP、人形键入 |
| [Stealth 概览](https://www.kernel.sh/docs/browsers/bot-detection/overview.md) | stealth、ISP 代理、推荐实践 |
| [Profiles](https://www.kernel.sh/docs/browsers/profiles.md) · [Proxies](https://www.kernel.sh/docs/proxies/overview.md) | 状态复用与出口选择 |
| [CLI 参考](https://www.kernel.sh/docs/reference/cli.md) | `kernel` CLI 与本文 `$KB` 的对应关系 |
| [`.dsh/skills/kernel-cloud-browser/SKILL.md`](/home/ubuntu/projects/re-workspace/.dsh/skills/kernel-cloud-browser/SKILL.md) | 本机实测的网关行为与已验证的坑（权威） |
| [KNOWN-PITFALLS.md](KNOWN-PITFALLS.md) | 注册环节坑清单（现象 / 根因 / 对策 / 落地层） |
