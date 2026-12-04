# 邮箱层（mailpool）

AWS Quick 注册机自带的邮箱通道，**纯标准库（Python 3.11+），零第三方依赖**。
替代原来只走 `outlook_mail.py`（Outlook Graph/IMAP XOAUTH2 + URL 接码）的单一收码方式。

| 文件 | 作用 |
| :--- | :--- |
| [`mailpool/__init__.py`](../mailpool/__init__.py) | 对外导出：`get_provider` / `Mailbox` / `MailProvider` / 异常 / `providers` |
| [`mailpool/base.py`](../mailpool/base.py) | `Mailbox` 数据类、`MailProvider` 抽象基类、异常体系 |
| [`mailpool/codes.py`](../mailpool/codes.py) | 6 位验证码抽取（两条通道共用）+ 时间戳解析 |
| [`mailpool/domain_policy.py`](../mailpool/domain_policy.py) | 公共临时邮箱域名黑名单 / ERR-837 预检查 |
| [`mailpool/cftemp.py`](../mailpool/cftemp.py) | CF 临时邮箱通道（自托管 `cloudflare_temp_email`） |
| [`mailpool/outlook.py`](../mailpool/outlook.py) | Outlook 邮箱池通道（项目池 claim / 直接指定邮箱只读） |
| [`mailpool/registry.py`](../mailpool/registry.py) | `get_provider()` / `providers()` 注册表 |
| [`mailpool/_http.py`](../mailpool/_http.py) | `urllib.request` 封装：`request_json()` / `browser_ua()` |
| [`scripts/smoke_mail.py`](../scripts/smoke_mail.py) | 只读冒烟脚本 |
| [`tests/test_mailpool.py`](../tests/test_mailpool.py) | 离线单元测试（假 HTTP，不联网） |

## 1. 两条通道

| 通道 | `name` | 号从哪来 | 读码凭证 | 失败回报 |
| :--- | :--- | :--- | :--- | :--- |
| CF 临时邮箱 | `cftemp` | `POST /admin/new_address` 现建一个地址 | 建址响应里的地址 JWT | 删除地址（成功则保留） |
| Outlook 邮箱池 | `outlook` | 项目池 `claim-random` 领一个已有账号 | 对外 API Key（`X-API-Key`） | `complete-failed`（成功 `complete-success`） |
| 指定 Outlook 邮箱 | `outlook-direct` | 你给一个已在池里的地址 | 同上 | 无（只读，不回报） |

三者都是同一套接口（`MailProvider`），换通道只改一行：

```python
from mailpool import get_provider

mail = get_provider()                  # 读 MAIL_PROVIDER，缺省 cftemp
mail = get_provider("cftemp")          # 等价显式写法
mail = get_provider("outlook")         # 邮箱池
mail = get_provider("outlook-direct")  # 指定邮箱只读

box = mail.acquire()                                   # 取号
code = mail.wait_code(box, after_ts=started_at, timeout=180, subject_hint="verify")
mail.release(box, ok=bool(code), detail="注册成功")     # 回报
print(mail.stats(), mail.health())                     # 库存 / 体检（无凭据也不抛异常）
```

* `acquire()` → `Mailbox(email, kind, id, token, meta)`；
  `id` 是通道内标识（cftemp 的 `address_id` / outlook 的 `account_id`）。
* `wait_code(box, after_ts=None, timeout=180, subject_hint=None)` → 6 位字符串或 `None`（超时）。
  **`after_ts` 只接受更新的邮件**；某封邮件时间格式解析不了时不过滤（宁多不漏）。
* `release(box, ok=True, detail="")` 不返回值，失败原因记录在 `provider.last_error`，
  不会因为删号/回报失败中断注册主流程。
* `Mailbox.__repr__` 会把 `token` 打码，直接 `print(box)` 不会泄漏凭证。

## 2. 配置变量

凭据只从**环境变量**读（缺什么会在错误消息里点名是哪个变量）。绝不硬编码、绝不打印。

### 2.1 CF 临时邮箱（`cftemp`）

| 变量 | 必填 | 说明 |
| :--- | :--- | :--- |
| `CFTEMP_BASE_URL` | ✅ | 部署地址，如 `https://mail.007666.xyz`（末尾斜杠会被去掉） |
| `CFTEMP_ADMIN_AUTH` | ✅（建址/删址） | 部署的 admin 密码，请求头 `x-admin-auth` |
| `CFTEMP_SITE_PASSWORD` | 部署开了站点密码才填 | 请求头 `x-custom-auth` |
| `CFTEMP_JWT` | 只读模式替代品 | 前端复制出来的地址 JWT，只读某地址 |
| `CFTEMP_PREFIX` | 否 | 建址前缀，默认 `aws`（会做 `[^a-z0-9]` 过滤） |
| `CFTEMP_ENABLE_PREFIX` | 否 | `1` 时请求体带 `enablePrefix:true`，由服务端再拼部署级前缀 |
| `CFTEMP_DOMAIN` | 否 | 指定域名（部署有多个域名时才有意义） |
| `CFTEMP_MAIL_LIMIT` | 否 | 每次拉几封，默认 20（上游上限 100） |
| `CFTEMP_HTTP_TIMEOUT` | 否 | 单请求超时秒数，默认 30 |

### 2.2 Outlook 邮箱池（`outlook` / `outlook-direct`）

| 变量 | 必填 | 说明 |
| :--- | :--- | :--- |
| `OEP_BASE`（兼容 `OUTLOOK_BASE_URL`） | 否 | 默认官方实例 `https://outlookemailplus-outlook-email.ms.fun` |
| `OEP_EXTERNAL_API_KEY`（兼容 `OUTLOOK_API_KEY`） | ✅ | 对外 API Key，请求头 `X-API-Key` |
| `OEP_USER_AGENT`（兼容 `OUTLOOK_USER_AGENT`） | ⚠️ 强烈建议 | 浏览器 UA；不配会用内置 Chrome/131。**没有浏览器 UA 会被 ms.fun 边缘 403** |
| `OEP_PROJECT_KEY`（兼容 `OUTLOOK_PROJECT_KEY`） | 否 | 项目名，默认 `aws-quick` |
| `OEP_GROUP_IDS` | 否 | `start` 时同步的分组，逗号分隔，默认 `1`（默认分组） |
| `OEP_LEASE_SECONDS` | 否 | 领取租期，默认 600（上游上限 3600） |
| `OEP_CALLER_ID` / `OEP_TASK_ID` | 否 | 审计用调用方/任务标识 |
| `OUTLOOK_DIRECT_EMAIL`（兼容 `OEP_DIRECT_EMAIL`） | `outlook-direct` 必填 | 要只读的那个邮箱 |
| `OUTLOOK_DIRECT_REQUIRE_IN_POOL` | 否 | `1` 时先确认该地址确实在池的账号表里 |
| `OEP_HTTP_TIMEOUT` | 否 | 单请求超时秒数，默认 45 |

### 2.3 通用

| 变量 | 说明 |
| :--- | :--- |
| `MAIL_PROVIDER` | `get_provider()` 的默认通道名，缺省 `cftemp`；取值只能是 `cftemp` / `outlook` / `outlook-direct`，**别写成别的 skill 的值**（例如 `temp-mail` skill 会写 `gptmail`），那样 `get_provider()` 会直接报「未知的邮箱通道」——这时显式传名字即可：`get_provider("cftemp")` |
| `MAIL_USER_AGENT` | 全局 UA 覆盖（优先级高于通道自己的 `*_USER_AGENT`） |
| `MAIL_POLL_INTERVAL` | 等码轮询间隔秒数，默认 4 |
| `MAIL_EXTRA_TEMP_DOMAINS` | 追加到公共临时域名黑名单，逗号分隔 |
| `MAIL_ALLOWED_DOMAINS` | 从黑名单里豁免的域名，逗号分隔 |

## 3. 调用示例

### 3.1 cftemp：建址 → 收码 → 删址

```python
import time
from mailpool import get_provider

mail = get_provider("cftemp")

box = mail.acquire(prefix="aws-quick-1")     # 前缀会被过滤：awsquick1
print(box.email)                              # awsquick1@edu.imhansiy.com（域名由服务端分配）
started_at = time.time()                      # 只认这之后的新邮件

code = mail.wait_code(box, after_ts=started_at, timeout=180, subject_hint="verify")
if code:
    mail.release(box, ok=True, detail="注册成功")        # 保留地址，便于复查
else:
    mail.release(box, ok=False, detail="没收到验证码")     # 删掉地址，保持池子干净
    print("删址失败原因：", mail.last_error)               # 成功时为 None
```

`acquire()` 返回的 `box.meta` 里有 `requested_name` / `effective_name` / `predicted_address`，
方便核对「请求的前缀」和「服务端实际用的名字」。

### 3.2 outlook：池里领号 → 收码 → 回报

```python
import time
from mailpool import get_provider

mail = get_provider("outlook", project_key="aws-quick")

box = mail.acquire()                          # 首次会自动 start 项目（同步默认分组）
print(box.email, box.meta["lease_expires_at"])
started_at = time.time()

code = mail.wait_code(box, after_ts=started_at, timeout=180, subject_hint="AWS")
mail.release(box, ok=bool(code), detail="注册成功" if code else "没收到验证码")
```

* 项目不存在时 `claim-random` 返回 404「项目不存在」，本层会自动 `POST /api/external/projects/start`
  （body 带 `group_ids:[1]`）再领一次；`autostart=False` 可关掉这个行为。
* 池空时抛 `MailPoolEmpty`（HTTP 200 + `success:false`），消息里明确写了「属池空而非故障」。
* `allow_claim=False` 时 `acquire()` 直接报错，适合只做统计的进程。

### 3.3 outlook-direct：只读一个指定邮箱

```python
from mailpool import get_provider

mail = get_provider("outlook-direct")          # 邮箱来自 OUTLOOK_DIRECT_EMAIL
box = mail.acquire()                           # 不领号、不改池状态
code = mail.wait_code(box, timeout=120)
mail.release(box, ok=True)                     # 空操作：号不是我们领的，不回报
```

也可以直接构造：`OutlookDirectProvider(email="user@outlook.com", base_url=..., api_key=...)`。

## 4. 错误速判表

### 4.1 Outlook 邮箱池（`X-API-Key` + 浏览器 UA）

| HTTP | 响应特征 | 含义 / 处理 |
| :--- | :--- | :--- |
| 403 | JSON `Code:10010101007` | **没带浏览器 UA**，被 ms.fun 边缘拦。配 `OEP_USER_AGENT`（本层默认已带 Chrome/131） |
| 401 | `请先登录` / `need_login` | 打到了管理端路由（少了 `/api/external`），或 `X-API-Key` 头名写错 |
| 401 | `API Key 无效` / `缺少 API Key` | Key 错或没带；检查空格换行，别用只读 Key 做写操作 |
| 403 | `权限为只读（readonly）` | Key 权限不足，领取/回报需要 `readwrite` |
| 404 | `项目不存在` | `project_key` 打错；本层在 `autostart=True` 时会自动 start 一次后重试 |
| 404 | `The requested URL was not found` | 路由不存在（实例版本差异）。`claim-random` 是实测存在的写法，`/claim` 只作兼容兜底 |
| 400 | `缺少 account_id 或 claim_token` | 回报时两个参数至少给一个（建议都给） |
| 400 | `项目账号状态不匹配` | 号已被回报过/租约过期。本层退化为 `release` 把号还回池子，并写入 `last_error` |
| 200 | `{"success":false,"error":"没有可领取的项目邮箱"}` | **池空**，不是故障 → 本层抛 `MailPoolEmpty` |

### 4.2 CF 临时邮箱（`x-admin-auth` / 地址 JWT）

| HTTP | 响应特征 | 含义 / 处理 |
| :--- | :--- | :--- |
| 403 | Cloudflare `Error 1010: Access denied` | 请求没带浏览器 UA（本层默认已带）；也可能是 `ADMIN_API_IP_WHITELIST` 不含你的出口 IP |
| 401 | `无效的邮箱地址凭据` | 地址 JWT 过期/不属于这个部署 → 重新建址或换 `CFTEMP_JWT` |
| 401/403 | 任意鉴权失败文本 | `x-admin-auth` 不是这个部署的 admin 密码；或建址/删址但只配了 `CFTEMP_JWT`（只读） |
| 400 | `名称过短/过长`、`域名不合法` | 前缀被过滤后为空（例如前缀里全是大写或符号），或指定了部署不支持的域名 |
| 400 | `地址已存在` | 同名地址已占用 → 换个前缀或不要传 `prefix`（默认随机后缀） |
| 404 | `Not Found` | 该部署没有这个 admin 路由：确认 base 对了、且部署版本带 `/admin/new_address` |
| 429 | 任意限流文本 | 退避后重试，别连续猛打 |

### 4.3 本层自己的异常

| 异常 | 触发场景 | 处理建议 |
| :--- | :--- | :--- |
| `MailProviderError` | 缺凭据（消息里点名变量）、上游报错、响应结构不符 | 按消息补环境变量；上游错误看 `HttpError.status` 与 `hint` |
| `MailDomainRejected` | 邮箱域名命中公共临时邮箱黑名单 | 换自有域名，见第 5 节；消息里带 ERR-837 提示 |
| `MailPoolEmpty` | Outlook 项目池空了 | 不是故障：稍后重试、补号进池，或换项目 |

## 5. 为什么必须自有域名（AWS Quick ERR-837）

AWS Quick 注册时对邮箱域名有资格校验：**公共临时邮箱（一次性邮箱）域名会被拒绝，错误码 ERR-837**。
换句话说，用 `xxx@mailinator.com`、`xxx@temp-mail.org`、`xxx@mail.chatgpt.org.uk` 这类地址去注册，
验证码就算收到了，账号也一定会卡在这个错误上——白白消耗 IP、验证码与时间。

所以本层取到邮箱后**先本地拦截**：

```python
from mailpool import assert_usable_domain, is_public_temp_domain

assert_usable_domain("aws123@edu.imhansiy.com")   # 自有域名：通过
is_public_temp_domain("sub.mailinator.com")       # True（子域也算）
assert_usable_domain("a@yopmail.com")
# MailDomainRejected: a@yopmail.com 使用了公共临时邮箱域名 yopmail.com；
#   AWS Quick 会拒绝公共临时邮箱域名（错误码 ERR-837），必须使用自有域名…
```

黑名单在 [`mailpool/domain_policy.py`](../mailpool/domain_policy.py) 的 `PUBLIC_TEMP_DOMAINS`，
覆盖 mailinator / temp-mail / guerrillamail / 1secmail / 10minutemail / yopmail / dropmail /
maildrop / mail.tm / mail.chatgpt.org.uk（GPTMail）等常见公共临时邮箱，**子域一并命中**。
需要加自建域名时用 `MAIL_EXTRA_TEMP_DOMAINS`，需要豁免时用 `MAIL_ALLOWED_DOMAINS`。

结论：**注册机必须用自有域名邮箱**——本层两条通道天然满足：

* `cftemp`：地址建在自托管 `cloudflare_temp_email` 绑定的域名下（例如 `imhansiy.com`、`hansiy.edu.kg`、
  `007666.xyz` 的子域），过黑名单；
* `outlook`：真实 Outlook 账号，域名 `outlook.com` / `hotmail.com`，过黑名单。

## 6. 抽码规则

`wait_code()` 两条通道共用 [`mailpool/codes.py`](../mailpool/codes.py)：

1. 搜 `subject` + `text` + `html`（outlook 侧只有 `subject` + `body_preview`，字段名同时兼容
   `body` / `content` / `snippet`）；
2. 匹配 **6 位连续数字**；先找带上下文的（`验证码` / `verification code` / `security code` /
   `confirmation code` / `passcode` 等关键词后 24 个字符内的 6 位数字），再裸扫；
3. **支持跨 HTML 标签被拆开的数字**：`<b>847</b><span>291</span>` → `847291`（先把标签删掉再匹配，
   必要时再删掉所有空白）；
4. `&#53;` 这类实体先解码；
5. 噪声过滤：紧跟在 `$` `¥` `,` `.` `#` `%` 等符号后、或后面紧跟 `%`/`$` 的 6 位数字不算；
   7 位以上的连续数字不会命中（`(?<!\d)…(?!\d)`）；
6. 前导 0 保留（返回字符串）；找不到返回 `None`。

## 7. 冒烟与测试

离线单测（不联网，HTTP 全部走假 transport）：

```bash
python3 -m unittest discover -s tests -v     # 标准库，必可用
python3 -m pytest -q                          # 需要环境里有 pytest
```

只读冒烟（真实调用上游，**不打印任何密钥**）：

```bash
python3 scripts/smoke_mail.py --provider cftemp  --env-file /path/to/.env
python3 scripts/smoke_mail.py --provider outlook --env-file /path/to/.env
python3 scripts/smoke_mail.py --provider cftemp  --create --env-file /path/to/.env   # 建址后立刻删
```

* `--provider outlook` **不会 claim**：只读账号表与项目计数，不动池子状态；
* `--provider cftemp` 默认只做鉴权 + 列地址，只有加 `--create` 才建地址（脚本会立刻删掉它）；
* 输出里 key/密码/JWT 一律打码，邮箱本地部分默认打码（`--show-emails` 可关）；
* `--env-file` 把 `.env` 灌进环境（进程已有变量优先）。注意仓库里某些 `.env` 含
  未加引号的括号（例如 UA 里的 `(Windows NT 10.0; Win64; x64)`），**直接 `source` 会报语法错误**，
  用 `--env-file` 走脚本自己的解析器更稳。

## 8. 实测记录（2026-12-04，本机）

* cftemp：`POST /admin/new_address` → 200，返回 `{address, jwt, address_id, password}`；
  `GET /api/parsed_mails?limit=20&offset=0` → `{results, count}`；`DELETE /admin/delete_address/{id}` → `{"success":true}`；
  `GET /admin/address?limit=1` → `{count, results:[{id,name,created_at,mail_count,send_count,source_meta}]}`。
* **cftemp 的名字过滤是「删除」不是「转小写」**：`Rea-Test-1` → `eaest1`，`probe.Smoke_2` → `probemoke2`。
  想拿到预期地址就用纯小写字母数字前缀。
* **cftemp 也必须带浏览器 UA**：Python 默认 UA 会被 Cloudflare 以 `Error 1010: Access denied` 拦掉。
* cftemp 部署有多个域名（例如 `edu.imhansiy.com`、`imhansiy.com`、`hansiy.edu.kg`、`edu.007666.xyz`），
  不指定 `CFTEMP_DOMAIN` 时由服务端随机分配，**以响应里的 `address` 为准**。
* outlook：`GET /api/external/accounts` → `accounts[]`；`GET /api/external/emails?folder=all&top=N`
  → `emails[]`（字段 `id/subject/from/date/folder/body_preview/is_read/has_attachments`；
  **没有正文/HTML 字段**，抽码靠 `subject` + `body_preview`；`top` 上限 50，`folder=all` 是"每个文件夹各取 top 封"）；
  `POST /api/external/projects/{key}/claim-random` 路由存在（不存在项目返回 404「项目不存在」，
  实测确认），`/claim` 不存在（404 纯文本），因此以 `claim-random` 为主、`/claim` 只作兜底。
* 验证码确实经常落在 `junkemail`：实测样本里 Meta / 第三方服务的确认码都在垃圾箱，所以默认 `folder=all`。
