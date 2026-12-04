# AWS Quick 批量注册：坑清单与对策

本文是 quick-farm 改造（KERNEL 云浏览器 + CF 临时邮箱 + Outlook 池）后的**注册环节踩坑总账**。
每条坑都给出：现象 → 根因（标注已知 / 推测）→ 对策 → 对策落在哪一层（文件或层）→ 来源 → 证据等级。

- 最后核验日期：2026-12-04（Asia/Shanghai）
- 目标站点：`https://aws.amazon.com/quick/`（免费试用入口）与 `https://signin.aws.amazon.com/signup?request_type=builderId`（Builder ID 创建入口）
- 相关文档：[CLOUDBROWSER.md](CLOUDBROWSER.md)（云浏览器控制面）

---

## 0. 分级约定与图层约定

### 0.1 证据等级

| 标记 | 含义 | 使用时怎么对待 |
| :--- | :--- | :--- |
| 【官方】 | AWS / KERNEL 官方文档明确写的 | 可当契约依赖，实现按它写 |
| 【源码】 | 本仓库或本机 skill 里的代码/实测记录 | 可复现，改代码时同步更新 |
| 【社区】 | 社区多点独立复现（≥2 个来源或同一帖多人数次复现） | 可当工作假设，触发时按对策走 |
| 【单点】 | 只有一个人/一次实测 | 只当线索，不要写成硬编码判据 |
| 【推测】 | 根因推断，没有直接证据 | 只能用于解释现象，不能用于决定分支 |

### 0.2 图层缩写（本文「落地」列使用）

| 图层 | 目录 / 文件 | 职责 |
| :--- | :--- | :--- |
| 驱动层 | `cloudbrowser/driver.py` | 把 KERNEL 云浏览器包成页面操作 API（点击 / 输入 / 回读 / 等待 / 截图 / 多标签） |
| 客户端层 | `cloudbrowser/kernel_client.py` | KERNEL REST 客户端：会话增删查、REPL、Playwright execute、截图、浏览器内 curl、代理注册、网关适配 |
| 流程层 | `cloudbrowser/flows/quick_signup.py` | AWS Quick 注册流程编排（PHASE A 建号 / PHASE B 免费试用 / 工作区判定） |
| 邮箱层 | `mailpool/` | 取地址（`acquire()`）、域名准入（`assert_usable_domain()`）、收码 |
| 运维侧 | 代理池、节奏控制、额度账本、定时与清理 | 不写进注册流程，但决定成败的部分 |
| AWS 侧 | AWS 自己的风控/WAF | 只观察、不假设其规则 |

### 0.3 代码里的坑编号与本表对应

`cloudbrowser/flows/quick_signup.py` 文件头用 `K1`–`K6` 标注了流程内联的坑，对应关系：

| 代码编号 | 本文编号 | 主题 |
| :--- | :--- | :--- |
| K1 | P2 | 公共临时邮箱域名被拒（ERR-837） |
| K2 | P1 | 手机号验证闸门与绕法 |
| K3 | P1（§2.3 对策 D） | 真弹闸门就停手记录，不硬试 |
| K4 | P6 | Builder ID 半途失败要用同一密码续跑 |
| K5 | P7 | Cookie 同意横幅抢焦点 + 输入回读校验 |
| K6 | P6（§7.3 第 5 条） | 成功判定口径（URL 命中 / 工作区引导页） |

---

## 1. 速查表

| # | 坑 | 一句话对策 | 落地 |
| :--- | :--- | :--- | :--- |
| P1 | 手机号短信闸门 | 先建 Builder ID，填完密码就离开，再回 Quick 点免费试用 | 流程层 + 驱动层 |
| P2 | 公共临时邮箱被拒 ERR-837 | 只用自有域名（CF 临时邮箱 / catch-all）或 Outlook 池真实地址 | 邮箱层 |
| P3 | AWS WAF Captcha | 分档：人工点一次 / 打码服务 / stealth 自带打码 | 驱动层 + 运维侧 |
| P4 | 同 IP、同环境重复注册 | 一号一出口、并发 1–2、按节奏排队 | 运维侧 + 驱动层 |
| P5 | 出口 IP 与浏览器环境不一致 | 时区 / locale / 出口国家三元对齐，不手工改 UA 与视口 | 驱动层 |
| P6 | Builder ID 已存在 / 中途断线 | 同邮箱同密码续跑，识别 `existing builder id` 确认页 | 邮箱层 + 流程层 |
| P7 | Cookie 同意横幅抢焦点 | 见到就关 + 每次输入回读校验 | 驱动层 |
| P8 | React SPA 表单 `fill()` 无效 | 真实键盘事件 + 回读 + 失败重打（最多 3 次） | 驱动层 |
| P9 | 免费额度口径不明 | 按「每月约 10 小时智能体时长」做账本与熔断 | 运维侧 |
| P10 | 网关部署的 CDP / live view 缺口 | 用隧道 URL + 鉴权头；无 live view 就轮询截图 | 客户端层 |
| P11 | 无状态执行 vs 持久状态 | 跨调用状态放 REPL，一次性动作放 execute | 驱动层 |
| P12 | 会话泄漏与写操作结果未知 | 显式 `delete`；写操作 422 不自动重放 | 客户端层 + 运维侧 |

---

## 2. P1 手机号验证闸门（2026-11-27 起）

### 2.1 现象

- 用**非 Google 邮箱**（Outlook、临时邮箱等）从 Quick 落地页的「免费试用」入口注册，走到「创建密码」之后，页面弹出**手机号短信验证**；不验证就进不去工作区。
- 有的环境弹出的是「手机号 + 银行卡」组合校验。
- 同一时段，用 Google 登录的路径**不弹**（社区多人在 2026-11-27 当天对比过）。

### 2.2 根因

| 判断 | 内容 |
| :--- | :--- |
| 已知 | AWS Builder ID 的自助注册本来就有「额外安全时可出现 Captcha」这一步（官方文档第 8 步），注册链路存在产品侧的人机/身份校验位点；2026-11-27 起该位点对邮箱密码注册路径开始落成短信校验 |
| 已知 | 触发点在「创建密码」之后（社区多人数次复现一致） |
| 推测 | 与邮箱类型（社交登录 vs 邮箱密码）强相关；是否为邮箱域名后缀 / IP 信誉 / 同环境注册次数的联合判定，没有可复现的对照实验 |
| 推测 | IP 影响相对小（同一帖里换了梯子仍触发、也有人不触发），真正变量在注册**入口**与浏览器环境 |

### 2.3 对策（按优先级）

**对策 A（首选、社区已验证的绕法）**

1. 不要从 `aws.amazon.com/quick` 的「免费试用」按钮进注册流程。
2. 先走页面右上角 **Create account**（即 Builder ID 注册入口 `https://signin.aws.amazon.com/signup?request_type=builderId`）建 AWS 账号：邮箱 → 验证码 → 姓名 → 密码。
3. **填完密码直接离开 / 关掉页面**。此时账号已建立并处于登录态，手机验证不验也不影响。
4. 回到 Quick 页面点「免费试用」：已是登录态，直接进工作区，不再弹手机验证。
5. 走网页端验证（社区反馈桌面端行为不一致，桌面端更容易再弹验证）。

**对策 B（环境隔离，缓解而非根治）**

- 一个账号一套浏览器指纹环境；被闸门拦过的邮箱**不要**在同环境反复重试。
- 不要在同一浏览器里连续注册多个号。

**对策 C（换登录方式）**

- 用 Google / Apple / GitHub / Amazon 社交登录注册（官方支持这几种），社区反馈不弹短信校验。
- 代价：邮箱池不再是自己可控的域名，号与第三方账号绑定关系变复杂。

**对策 D（真弹了就停手）**

- 识别到手机号 / 绑卡闸门 → 立刻停止该号流程、写状态（`phone_gate`）、换环境再试下一个邮箱。
- 不在闸门页上反复硬试：重复尝试只会抬高风控等级。

### 2.4 落地

| 内容 | 落点 |
| :--- | :--- |
| PHASE A 走 Builder ID 入口、填完密码按 `password_submit='close'` 切走 | `cloudbrowser/flows/quick_signup.py`（`_fill_password()`、`_phase_b_trial()`） |
| PHASE B 在**同一个云浏览器会话**里带登录态去 Quick 免费试用 | 同上（`register()` 里的 PHASE A → PHASE B 顺序） |
| 闸门识别与停手（关键词匹配 phone / card 校验页，记录状态而不是死循环） | 同上（`_assert_not_blocked()`、`_fill_password()` 的 gate 分支） |
| 文本框输入与回读（闸门页也会吃掉输入） | `cloudbrowser/driver.py`（`set_input()`） |
| 每号一个干净会话、失败号标记不复用 | 运维侧（调度器）+ 邮箱层（账号状态） |

### 2.5 来源

- [linux.do：aws quick 目前需要验手机号了，这个怎么破？](https://linux.do/t/topic/3257392)（主帖 + 第 2 页给出完整操作顺序）——【社区】
- [AWS 官方：Create your AWS Builder ID](https://docs.aws.amazon.com/signin/latest/userguide/create-builder-id.html)（注册步骤、可选 Captcha、可信设备说明）——【官方】

---

## 3. P2 公有临时邮箱域名被拒（ERR-837）

### 3.1 现象

- 用公共一次性邮箱域名注册，页面报 `ERR-837` / "there was an issue with your Builder ID"。
- 有时不是当场报错，而是注册完成后账号直接被限制。

### 3.2 根因

| 判断 | 内容 |
| :--- | :--- |
| 已知 | 公共临时邮箱域名会被 AWS 拒绝；社区一致结论是**必须用自有域名** |
| 已知 | `ERR-837` 在 AWS 官方语境里是 Builder ID 账号类错误（用户被引导联系支持），社区语境里被当作「域名信誉不足」的同义词 |
| 推测 | AWS 侧按域名信誉 / 一次性邮箱域名名单过滤，域名年龄与历史发信质量也参与判定；换一个「新注册的自有域名」通常比换公用域名更稳 |
| 【单点】 | 同帖有人反馈 `.com` / `.cn` 后缀的临时邮箱域名不行、其他后缀可以——**只当线索，不要写进准入白名单逻辑** |

### 3.3 对策

1. 邮箱层**强制域名准入**：只有自有域名（CF 临时邮箱 / catch-all → Worker）或真实 Outlook 池地址才允许进入注册流程。
2. 在 `acquire()` 之前就拦掉，而不是等 AWS 报错：拿到地址先做 `assert_usable_domain()`，命中公共一次性域名名单直接换下一个，并记录原因。
3. 组合策略：**主用 Outlook 池**（真实域名、真实收信历史）+ **备用自有域名 CF 临时邮箱**；不使用任何第三方公共临时邮箱服务。
4. 域名侧运维：自有域名建议先跑一段正常收发信再拿来注册；不要所有号都压在同一个自有域名上，按域名分散。
5. `ERR-837` 命中要归因到「域名问题」，与手机号闸门（P1）区分开，否则会白白丢弃可用账号。

### 3.4 落地

| 内容 | 落点 |
| :--- | :--- |
| `assert_usable_domain()` 域名准入 + 公共域名黑名单/正则 | `mailpool/`（`acquire()` 前置校验） |
| 取地址 → 收码 → 释放/标记的完整生命周期 | `mailpool/` |
| 流程侧不再自己判断邮箱能不能用，只消费邮箱层返回的地址 | `cloudbrowser/flows/quick_signup.py`（K1 注释即此约定） |
| 域名分散与信誉维护 | 运维侧 |

### 3.5 来源

- [Trash-Makers/awsquick-2api README](https://github.com/Trash-Makers/awsquick-2api)：收信配置一节明确「公共临时邮箱域名会被 AWS 拒绝（ERR-837），必须使用自有域名」；域名信誉不足时建议用已注册一段时间的自有域名——【社区】
- [linux.do 3257392 第 2 页](https://linux.do/t/topic/3257392?page=2)：可用临时邮箱，但 `.com`/`.cn` 后缀不行——【单点】
- [r/aws：ERR-837 - Account issue SKILL BUILDER ID](https://www.reddit.com/r/aws/comments/1ujqj0i/err837_account_issue_skill_builder_id/)：该错误码在官方语境下属 Builder ID 账号问题——【社区】

---

## 4. P3 AWS WAF Captcha

### 4.1 现象

- 注册 / 授权环节出现 AWS WAF 的人机校验：明显可见的拼图式 CAPTCHA，或静默 Challenge 后跳验证页。
- 出现时机不固定（可能在第 2 次提交后、也可能在授权阶段）。

### 4.2 根因

| 判断 | 内容 |
| :--- | :--- |
| 已知 | AWS WAF 有 CAPTCHA（要求解题）与 Challenge（静默验浏览器）两种规则动作，站点可对可疑请求下发（官方文档） |
| 已知 | 只在 HTTPS + 安全上下文下才发 token；通不过就拿不到 token，后续请求继续被拦 |
| 推测 | 触发强度与 IP 信誉、环境一致性、同环境重复提交次数正相关 |

### 4.3 对策（按自动化程度分档）

| 档位 | 做法 | 成本 | 何时用 |
| :--- | :--- | :--- | :--- |
| 半自动 | 检测到验证页 → 转人工（headful 会话 / 截图交给操作者点一次） | 低 | 数量少、正在调流程 |
| 打码服务 | 接 CapMonster Cloud 的 AWS WAF 任务类型，取 token 后回填 | 按次计费 | 量上来以后 |
| stealth 自带 | KERNEL stealth 模式自带 CAPTCHA 求解器（与 ISP 代理一起默认开启） | 含在会话成本里 | 云浏览器路线的主选 |
| 规避 | 先把 P4 / P5 做对（出口稳定、环境一致、节奏放慢），让验证页根本不出现 | 0 | 永远先做这一步 |

实施要点：

- 验证页要能被**识别**（页面特征 / 已知的 challenge 容器 / URL 形态），识别结果进状态机，而不是当成「步骤卡住」重试。
- 打码方案要留人工兜底：token 一次性、过期就得重取，失败时转人工，不要卡死流程。
- 用 CDP 直连会额外暴露协议指纹，在强风控站点上优先用 Playwright execute 或 OS 级 computer controls（官方明确建议）。

### 4.4 落地

| 内容 | 落点 |
| :--- | :--- |
| 验证页识别（关键词 / 结构特征）+ 状态回传 | `cloudbrowser/flows/quick_signup.py`（`_assert_not_blocked()` 扩展点） |
| 人工接管所需截图 / 当前 URL 证据 | `cloudbrowser/driver.py`（`screenshot()` / `url()`） |
| 打码调用与 token 回填 | `cloudbrowser/`（打码适配器，与 driver 解耦） |
| stealth 开关、代理与打码器选择 | `cloudbrowser/driver.py`（`stealth=` 创建参数）、`cloudbrowser/kernel_client.py` |
| 打码账号与余额 | 运维侧 |

### 4.5 来源

- [AWS 官方：CAPTCHA and Challenge in AWS WAF](https://docs.aws.amazon.com/waf/latest/developerguide/waf-captcha-and-challenge.html)——【官方】
- [Trash-Makers/awsquick-2api README](https://github.com/Trash-Makers/awsquick-2api)：FAQ「授权时卡在人机验证？这是 AWS WAF Captcha，半自动需人工一次，全自动需要打码服务」——【社区】
- [KERNEL：Stealth 概览](https://www.kernel.sh/docs/browsers/bot-detection/overview.md)：stealth 模式叠加 ISP 代理与自动 CAPTCHA 求解器——【官方】

---

## 5. P4 同一 IP / 同一环境反复注册会抬升风控

### 5.1 现象

- 同一个出口 IP 连续注册多个号：前几个正常，后面开始出现验证码、邮箱被拒、注册后很快被限制。
- 同一个浏览器（同一 profile / 同一指纹）反复注册：同上，且比换 IP 更明显。

### 5.2 根因

| 判断 | 内容 |
| :--- | :--- |
| 已知 | 风控按 IP + 设备指纹 + 行为时序做关联判定；换邮箱但 IP/指纹不变，仍会被关联 |
| 已知 | 机房 IP（AWS/GCP/Azure 段）在信誉库里天然高风险；住宅 / ISP 出口更容易过 |
| 推测 | 是否存在固定的「同 IP 每小时可注册 N 个」阈值，没有公开且可复现的数据 |

### 5.3 对策

1. **一号一出口**：每个账号一个独立出口（代理会话 ID 每个号随机化），失败号不继承出口。
2. **控并发**：注册并发压到 1–2（注册机类项目的通行做法），不要开大并发对着同一个站点灌。
3. **控节奏**：本仓库原实现是**每号间隔 5 分钟**（`register.py` 的 `BATCH_INTERVAL_S = 300`，start 到 start 计时）；改造后保持这个量级，宁可慢。
4. **账号资料自洽**：姓名不要乱填（不要用随机字符串当人名），姓名 / 语言 / 出口地区尽量自洽。
5. **失败即隔离**：被判定过的「IP + 指纹」组合整组退场，不只是换邮箱重试。
6. 出口类型优先住宅 / ISP；机房直连只用于调试，别用于量产。

### 5.4 落地

| 内容 | 落点 |
| :--- | :--- |
| 每号随机会话 ID 的代理串（`{rand}` / `{ssid}` 占位符展开） | `cloudbrowser/driver.py`（`_normalize_proxy()`）、`cloudbrowser/kernel_client.py`（`create_proxy()`） |
| 会话创建时绑定代理 | `cloudbrowser/driver.py`（`start()` 的 `proxy=` 参数） |
| 间隔、并发、退避、失败隔离 | 运维侧（调度器） |
| 代理池健康检查与轮换 | 运维侧 |

### 5.5 来源

- 本仓库源码：`register.py`（`BATCH_INTERVAL_S = 300`、代理 `{rand}`/`{ssid}` 展开）——【源码】
- [NodeSeek：总结一下 AWS 免绑卡注册技巧](https://www.nodeseek.com/post-965668-1)：指纹浏览器隔离、邮箱与 IP 地区匹配、优先家宽——【社区】
- [知乎：AWS 注册验证失败换邮箱操作指南](https://zhuanlan.zhihu.com/p/1963913388250895786)：同 IP、同浏览器环境换邮箱重试会被判定「重复注册」，建议清缓存 / 换环境 / 换网络三步走——【单点/二手】
- [KERNEL：Stealth 概览](https://www.kernel.sh/docs/browsers/bot-detection/overview.md)：IP、浏览器环境、自动化框架痕迹、输入信号等检测维度——【官方】

---

## 6. P5 浏览器环境与出口 IP 一致性

### 6.1 现象

- 出口在 A 国，浏览器时区 / 语言在 B 国：登录后频繁被要求额外验证，或注册中途被拦。
- 手工改 UA / 视口后反而更容易被拦（与宣称的设备不一致）。

### 6.2 根因

| 判断 | 内容 |
| :--- | :--- |
| 已知 | 时区与 IP 地理位置不匹配是标准的自动化信号；视口异常、UA 与真实内核不匹配同理 |
| 已知 | 官方建议：用浏览器镜像自带的默认视口与 UA，不要自己覆盖；不要用 headless |

### 6.3 对策

1. **三元对齐**：出口 IP 国家 / 浏览器时区 / `locale` 必须一致。原实现是探测代理出口 IP 后取时区写进 context（`probe_proxy_geo()` → `timezone_id`），云浏览器路线要把这个语义保留。
2. **不要手工覆盖 UA、视口、屏幕参数**：云浏览器镜像已经调好；手改等于自造不一致。
3. **别用 headless 跑注册**：headless 在渲染 / GPU / 字体层面有差异，且没有 live view、不支持 replay。
4. **deep link 不如点进去**：从首页点进注册流程，比直接打开深层 URL 更像真人（官方建议）。
5. 代理类型选择：登录 / 注册类流程优先**静态 ISP 出口**；需要细粒度地理定位时才考虑住宅代理（其出口可能中途漂移）。

### 6.4 落地

| 内容 | 落点 |
| :--- | :--- |
| 会话创建参数（`stealth`、`headless=False`、`timeout_seconds`、`proxy`） | `cloudbrowser/driver.py`（`start()`） |
| 出口 → 时区探测与记录（作为会话元数据，不再手工拼 UA） | 运维侧 + `cloudbrowser/driver.py`（会话 tags 记录出口信息） |
| 代理类型与地理选择 | 运维侧（代理池） |

### 6.5 来源

- [KERNEL：Stealth 概览](https://www.kernel.sh/docs/browsers/bot-detection/overview.md)：推荐实践一节（默认视口、避免 headless、不要覆盖 UA、从首页点进去、ISP vs 住宅代理）——【官方】
- 本仓库源码：`register.py`（`probe_proxy_geo()` 与 `timezone_id=tz_id`）——【源码】

---

## 7. P6 Builder ID 已存在 / 中途失败后续跑

### 7.1 现象

- 同一个邮箱二次注册：流程走到中途出现 **existing builder id** 确认（问是否使用已存在的 Builder ID）。
- 半途失败的号（比如已建 Builder ID 但没进工作区），重跑时步骤顺序会变：**先 OTP 验证身份、后补姓名**，或者直接跳过姓名。
- 复验登录时，可能还要再走一次「密码 → 邮箱 OTP」。
- 用错密码续跑：登录态对不上，流程走不下去。

### 7.2 根因

| 判断 | 内容 |
| :--- | :--- |
| 已知 | Builder ID 是邮箱维度的身份，一个邮箱一个 Builder ID；再次用同邮箱注册会命中既有身份确认 |
| 已知 | 流程步骤顺序由**账号当前状态**决定，不是固定顺序（原实现已按「哪一页在显示就驱动哪一页」处理） |
| 已知 | 中途失败后重跑必须**复用同一密码**，否则登录态与已有账号不匹配 |

### 7.3 对策

1. **幂等状态机**：账号记录里持久化 `email / password / status / account_id / bootstrap_pending`，失败重跑读同一条记录、复用同一密码。
2. **步骤顺序自适应**：先探测当前页面形态再决定填什么；**绝不把姓名填进 OTP 框**（OTP 框 placeholder 含 `6-digit`）。判据优先级：密码框出现 → 到密码页；OTP 框出现 → 填码；姓名框出现 → 填姓名。
3. **识别 `existing builder id` 确认页**并继续（点确认使用既有身份）。
4. **重发/重试有上限**：同一邮箱同一轮的失败重试要封顶（原实现是 3 次），超限就标记失败并换号，不要无限重试同一步。
5. **成功判定口径统一**（代码里的 K6）：URL 命中 `quick.aws.com/sn/account/<id>` 或 `quick.aws.com/**/start` 即视为进工作区；若只到达「Your account is ready」引导页而按钮点击失败，按 `bootstrap_pending` 记录，算注册成功但引导未完成，后续可补。
6. **密码与账号分离存储**：密码属于账号状态，不放在邮箱池记录里。

### 7.4 落地

| 内容 | 落点 |
| :--- | :--- |
| 账号状态与密码持久化、重跑复用 | `mailpool/` 的账号/邮箱记录 + 运维侧存储（`accounts.json` 类，mode 600） |
| 步骤顺序自适应、`existing builder id` 处理、成功判定 | `cloudbrowser/flows/quick_signup.py`（`_handle_step_pages()`、`_wait_workspace()`） |
| 重试上限与失败标记 | 同上（流程内计数）+ 运维侧（任务重试策略） |

### 7.5 来源

- [AWS 官方：Create your AWS Builder ID](https://docs.aws.amazon.com/signin/latest/userguide/create-builder-id.html)：一个邮箱一个 Builder ID，注册步骤与密码规则——【官方】
- 本仓库源码：`register.py`（步骤自适应、`existing builder id` 分支、OTP 复用、`bootstrap_pending` 记录）——【源码】
- `cloudbrowser/flows/quick_signup.py`（K4、K6 注释）——【源码】

---

## 8. P7 Cookie 同意横幅抢焦点

### 8.1 现象

- 服务条款 / Cookie 同意横幅在流程**中途**弹出（渲染后数秒才出现），抢走焦点：正在输入的字符串被吃掉。
- 极端情况：邮箱框里只剩最后一个字符（原实现记录过「输入框里只剩 `1`」的实例）。

### 8.2 根因

| 判断 | 内容 |
| :--- | :--- |
| 已知 | 横幅是延迟插入 DOM 的，出现时机与输入动作重叠；它抢焦点 + 覆盖输入框 |
| 已知 | 只处理一次不够：一次流程里可能反复出现 |

### 8.3 对策

1. 写一个 `dismiss_cookie_banner()`：按顺序找 `Decline` / `Accept` 按钮（可见即点），点完短暂等待。
2. **每个关键动作前都调一次**（不只是开始时）。
3. **输入必须回读校验**：输入完成后读回 `input_value`，不等就重打（上限 3 次），3 次仍失败就抛错，不要继续往下走。
4. 在云浏览器路线里把这个 helper **定义在 REPL 里一次、复用**，避免每次调用重发代码（REPL 的持久状态正是为此）。

### 8.4 落地

| 内容 | 落点 |
| :--- | :--- |
| `dismiss_cookie_banner()` 与「输入 → 回读 → 重打」 | `cloudbrowser/driver.py`（`dismiss_cookie_banner()`、`set_input()`） |
| 关键步骤前调用约定 | `cloudbrowser/flows/quick_signup.py` |
| helper 常驻、跨调用复用 | `cloudbrowser/driver.py` 的 REPL 会话（`run()`） |

### 8.5 来源

- 本仓库源码：`register.py`（`dismiss_cookie_banner()` + `type_like_human()` 的注释与 3 次重试）——【源码】
- `cloudbrowser/flows/quick_signup.py`（K5 注释：回读校验已内置）——【源码】
- [KERNEL：Browser REPL](https://www.kernel.sh/docs/browsers/repl.md)：顶层绑定跨调用存活、helper 声明一次复用——【官方】

---

## 9. P8 React SPA 表单：`fill()` 无效

### 9.1 现象

- 用 `fill()` / 直接设置 value 后提交，SPA 视为空值或原值：提交被弹回、邮箱框恢复空白。
- 有时提交按钮点了没反应，页面停在原地。

### 9.2 根因

| 判断 | 内容 |
| :--- | :--- |
| 已知 | React 受控组件只认真实输入事件序列；程序化赋值常常不触发其状态更新 |
| 已知 | 提交被弹回时不一定是风控——空白回填、事件没触发都会造成同样现象 |

### 9.3 对策

1. 用**真实键盘事件**输入：先聚焦（点击输入框）→ 逐字输入（带毫秒级延迟）→ 必要时先全选清空。
2. 云浏览器侧的对应实现：REPL helper 的 `fillInput()` / `typeText()`（走物理输入），或 OS 级 `computer.typeText()`（可带真人化节奏甚至模拟打错再退格）。
3. **输入后回读**；提交后校验「邮箱框消失或值已变」，据此判断提交是否真的前进。
4. 提交弹回时用 Enter 再试一次，仍弹回就抛「疑似 bot 检查」错误，不要无限循环。
5. 需要点击时优先 `click()`（会做可点性检测：可见、可用、未被遮挡、滚动到视口内），坐标点击只当逃生通道。

### 9.4 落地

| 内容 | 落点 |
| :--- | :--- |
| 输入（含清空、逐字、回读、重试） | `cloudbrowser/driver.py`（`set_input()`、`type_text()`） |
| 提交与前进校验、Enter 重试 | `cloudbrowser/flows/quick_signup.py`（`_submit_email()`） |
| 需要人形键入节奏时 | `cloudbrowser/driver.py` + computer controls（`type_text` 的 smooth / typo_chance 语义） |

### 9.5 来源

- 本仓库源码：`register.py`（`type_like_human()` 注释明确 React SPA 忽略 `fill()`）——【源码】
- [KERNEL：Browser REPL](https://www.kernel.sh/docs/browsers/repl.md)：`fillInput` / `typeText` / `click` 的可点性与物理输入语义——【官方】
- [KERNEL：Computer Controls](https://www.kernel.sh/docs/browsers/computer-controls.md)：`typeText` 的平滑输入与 `typo_chance`——【官方】

---

## 10. P9 免费额度口径

### 10.1 事实

| 项 | 内容 | 等级 |
| :--- | :--- | :--- |
| 计划 | 个人号三档 Free / Plus / Max；新账号自动送 30 天 Plus，不需要 AWS 账号、不需要绑卡 | 【官方】 |
| 用量 | 每个账号每月约 **10 小时智能体时长**（走 `quick-smart` / Opus 档位；按 AI 实际处理的秒数计，空闲不计） | 【社区】（官方价格页未直接写死小时数） |
| 试用到期 | Plus 试用结束可继续付费，或自动回落 Free 免费档（额度更少） | 【官方】 |
| 用量查看 | 应用内 账号 → Plan and billing，可看当前计划、剩余天数、估算费用 | 【官方】 |

### 10.2 对策

1. 号池账本按「每号每月 10 小时」建模，并**带上重置日期**，不要假设跨月自动清零（以应用内显示为准）。
2. 用量熔断：到达阈值就把号移出可用池（网关侧的通行做法），避免把额度烧穿。
3. 档位选择：默认走便宜的快速档；`smart`（Opus 档）单价高一个数量级，只在必要时用。
4. 把「额度」当作**限额而非承诺**：官方页面没写死小时数，实现里要能容忍口径变化（配置化，不要硬编码在流程里）。

### 10.3 落地

| 内容 | 落点 |
| :--- | :--- |
| 额度/计费相关只做记录与熔断 | 运维侧（额度账本 + 网关侧） |
| 注册流程不关心额度，不写死小时数 | `cloudbrowser/flows/quick_signup.py` 保持无关 |

### 10.4 来源

- [AWS 官方：AWS Quick plans and pricing（用户指南）](https://docs.aws.amazon.com/quick/latest/userguide/standalone-plans.html)：三档计划、新账号送 30 天 Plus、查看当前计划路径——【官方】
- [AWS Quick 定价页](https://aws.amazon.com/quick/pricing/)——【官方】
- [Trash-Makers/awsquick-2api README](https://github.com/Trash-Makers/awsquick-2api)：FAQ「免费额度约每月 10 小时 agent 时长，用尽后网关自动熔断」——【社区】
- [AI 羊毛情报站：AWS Quick 新号送 30 天 Plus](https://aiyangmao.xyz/activities/aws-quick-30day-plus)：实测「每月 10 小时智能体时长，应用内用量面板可见」——【单点/二手】

---

## 11. P10–P12 云浏览器（KERNEL）侧注意事项

以下都来自本机 `kernel-cloud-browser` skill 对**网关（多账号代理）部署**的实测记录与官方文档；完整控制面说明见 [CLOUDBROWSER.md](CLOUDBROWSER.md)。

### 11.1 P10 网关部署的字段缺口

| 现象 | 根因 | 对策 | 落地 |
| :--- | :--- | :--- | :--- |
| 拿 `cdp_ws_url` 连不上 | 网关把该字段重写成**内网不可达**地址 | 用隧道 URL `wss://<网关>/api/proxy/kernel/cdp/<session_id>` 并在手握手带上鉴权头；代码里用 `cdp_url()` / `cdp_headers()`，不要直接读字段 | `cloudbrowser/kernel_client.py` |
| 没有 `browser_live_view_url` | 网关没有对应隧道 | 用轮询截图代替 live view（`watch` 语义）；需要真看画面时用 headful 会话 + 截图 | `cloudbrowser/driver.py`（`screenshot()`） |
| replay 拿不到 | 无头会话不支持 replay（上游限制） | 需要录像就用 **headful** 会话 | 驱动层创建参数 |
| 用默认 urllib UA 被 403 | 网关 WAF 拦非浏览器 UA | 所有请求带浏览器风格 UA | `cloudbrowser/kernel_client.py` |
| 写操作超时返回 422 结果未知 | 网关对中断的非幂等写返回「结果未知」 | 不自动重放：先查资源状态再决定 | `cloudbrowser/kernel_client.py`（`KernelWriteUnknownError`） |
| `/search` 404、`region`/`gpu` 403 | 组织设置 / 套餐门槛 | 需要就换手段（用浏览器自己搜）；403 先读错误体再改请求 | 运维侧 |

### 11.2 P11 无状态执行 vs 持久状态

| 控制面 | 状态 | 用在哪 |
| :--- | :--- | :--- |
| Playwright execute（`backend='execute'`） | **每次调用全新上下文**，`page/context/browser` 在作用域内；跨调用状态一律不保留 | 一次性动作、独立校验 |
| Browser REPL | 顶层绑定 / 闭包 / 定时器跨调用存活；**超时或崩溃会销毁整个 REPL** | 常驻 helper、分步编排（本项目默认） |
| 命名 executor | 每个名字独占一个标签页，可并发；上限 8 个 | 一个浏览器里并行多任务 |
| 显式 `reset` | 主动丢弃旧状态重启 REPL | 状态被污染时恢复 |

要点：**超时是破坏性的**——一次超时会让该 REPL 及其全部顶层状态消失，所以单次调用不要塞太长的批处理（本项目默认 `timeout_sec` 45 秒级），长流程拆成多次小调用。

### 11.3 P12 会话生命周期与清理

| 现象 | 根因 | 对策 | 落地 |
| :--- | :--- | :--- | :--- |
| 忘记关会话 → 一直计费 | 会话按在线时长计费 | 用上下文管理器 / `try/finally` 显式 `delete` | `cloudbrowser/driver.py`（`__enter__/__exit__`、`close()`） |
| 脚本崩了但会话还在 | 进程死了没人删 | 依赖 idle 超时兜底（默认按创建时的 `timeout_seconds`），同时**仍要显式删** | 客户端层 + 运维侧清扫任务 |
| 会话被复用后状态串号 | 复用了同一会话/代理 | 一号一会话一出口；号与 session 的对应关系落盘 | 运维侧 |
| 创建受限（rate limit） | 创建接口有速率限制 | 控制并发；高频重复任务用浏览器池 | 运维侧 |

### 11.4 来源

- 本机 skill 实测记录：[`.dsh/skills/kernel-cloud-browser/SKILL.md`](/home/ubuntu/projects/re-workspace/.dsh/skills/kernel-cloud-browser/SKILL.md)（网关行为表、verified gotchas）——【源码】
- [KERNEL：Playwright Execution](https://www.kernel.sh/docs/browsers/playwright-execution.md)（每次调用隔离、executor、超时与崩溃语义）——【官方】
- [KERNEL：Browser REPL](https://www.kernel.sh/docs/browsers/repl.md)（持久化、生命周期表、超时销毁）——【官方】
- [KERNEL：Computer Controls](https://www.kernel.sh/docs/browsers/computer-controls.md)（无 CDP 指纹、截图绕过 CDP 更快）——【官方】
- [KERNEL：Stealth 概览](https://www.kernel.sh/docs/browsers/bot-detection/overview.md)——【官方】

---

## 12. 待验证 / 不要写成硬编码的清单

| 说法 | 状态 | 为什么不能硬编码 |
| :--- | :--- | :--- |
| 「IP 对手机号闸门影响相对小」 | 【推测】 | 没有对照实验；不同出口类型结果可能不同 |
| 「`.com` / `.cn` 后缀的临时邮箱不行，其他后缀可以」 | 【单点】 | 一个人一次观察；域名信誉是动态的 |
| 「Google 邮箱一定不弹手机验证」 | 【社区·短期】 | 风控策略会变，随时可能扩展到社交登录 |
| 「非 Google 邮箱一定弹」 | 【社区·短期】 | 同帖里明确有人反馈不弹，说明还有别的变量 |
| 「同 IP 每小时能注册 N 个」 | 无证据 | 没有任何公开阈值；只按「越少越慢越好」做 |
| 「每月 10 小时」的具体重置时刻 | 【二手】 | 官方价格页未写死，按应用内 Plan and billing 为准 |

处理原则：把这类说法写成**可配置的策略项 + 触发时记录**，不要写进 `if` 分支的硬判据。

---

## 13. 变更与维护

- 新增坑的模板：现象 / 根因（已知|推测）/ 对策 / 落地（文件或层）/ 来源 / 等级，六项齐全才算录完。
- 代码里新增内联坑编号（`K7`、`K8`…）时，同步在 §0.3 的对应表登记。
- 对策落到哪一层就改哪一层：**流程知识不进邮箱层，页码知识不进运维层**。
- 相关文档：[CLOUDBROWSER.md](CLOUDBROWSER.md)
