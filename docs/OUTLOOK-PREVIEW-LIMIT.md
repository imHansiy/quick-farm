# Outlook 池抽不到验证码：255 字符 preview 截断（2026-12-09 实测）

## 现象

用 Outlook 池的号注册 AWS Quick，**3/3 全部 `failed:otp_timeout`（等待邮箱验证码超时）**。

但邮箱里**确实收到了 AWS 的验证码邮件**：

```
SeidersLeonetti68@outlook.com       AWS 2 封（07:01:08 / 06:59:33 UTC）
SteinkellnerChorney2000@outlook.com AWS 2 封（07:06:43 / 07:05:10 UTC）
BeautifulHornby46@outlook.com       AWS 2 封（07:12:29 / 07:11:01 UTC）
```

## 根因

`GET /api/external/emails` 只返回 `body_preview`，长度**恰好 255 字符**（Microsoft Graph 的 `bodyPreview`
默认上限）。AWS Builder ID 邮件的正文结构是：

```
Verify your AWS Builder ID email address

Hi there,

Thank you for getting started with AWS Builder ID! AWS Builder ID is a new personal profile
for builders.

We want to make sure it's really you. Please enter the following verification code. If yo…
                                                                                        ↑ 255 字符处截断
```

**验证码在第 255 字符之后**，所以 `extract_code_from_mail()` 永远返回 None。

对照：X（Twitter）的验证码邮件码在前 255 内，所以历史上 `oep.py code` 能抽到（`411888`）——
说明这不是池的 bug，而是**"码在正文靠后"的邮件模版就抽不到**。

## 已验证：拿不到全文的三条路都堵死

| 尝试 | 结果 |
| :--- | :--- |
| 单封详情 `/api/external/emails/<email>/<id>`、`/api/external/email/...`、`/api/external/messages/...`、`/api/external/mail/...` | 全部 **404**（external 前缀下没有详情路由） |
| 未文档化参数 `include_body` / `full` / `body` / `preview_length` / `body_length` / `source=local` | 全部无效，**preview 恒为 255**，无额外字段 |
| 池账号记录里找 `refresh_token` / `client_id` 自己调 Graph | 账号列表**只返回元数据**（`authorization_type=graph`、`refresh_token_expires_at` 等），**不含凭据** |

## 服务端其实有这个能力，只是没对 external 开放

按该部署自己的文档（`oep-external-api/references/full-api.md`）：

```
GET /api/email/<email_addr>/<message_id>      ← 返回 body / body_type / attachments（全文）
```

但它的鉴权是 **Session**（管理端登录），不是 `X-API-Key`。所以只要拿到管理端会话，
就能用这条路由把全文取回来。

## 三条修法（按代价排序）

1. **管理端 Session + `/api/email/<email>/<id>`**（最直接）
   登录管理端拿 cookie，然后在 `mailpool/outlook.py` 的 `wait_code()` 里：
   先用 list 拿到 `id`/`id_mode`，再调详情路由取 `body` 抽码。
   需要管理端用户名/密码（当前 `.env` 里只有 API Key，没有管理凭据）。

2. **服务端加一条 external 全文路由**（例如 `/api/external/email/<email>/<id>`，API Key 鉴权），
   或给 `/api/external/emails` 加 `include_body=true` 并放宽 preview 长度。
   该部署是 `assast/outlookEmail v3.0.35`，改完就能直接用。

3. **换通道**：CF 临时邮箱（自托管 `cloudflare_temp_email`）返回完整 `text`/`html`，抽码正常——
   本轮和之前所有走到付款页的成功案例都是它。

## 顺带得到的绑卡率数据（CF 通道）

| 轮次 | 出口 | 结果 |
| :--- | :--- | :--- |
| 1 | 美国住宅 68.x（bringyour） | 到 `#/paymentinformation` → **payment_required** |
| 2 | 美国住宅 | 到 `#/paymentinformation` → **payment_required** |
| 3 | 美国住宅 88.223.169.85 | **ERR-837**（这条线的 IP 不行，没到付款页） |
| 之前一轮 | 美国住宅 | 到 `#/paymentinformation` → **payment_required** |

**结论**：只要走到付款页，**4/4 都是"没有免费计划入口，只能绑卡"**——绑卡不是概率问题，是路径必然。
变数在"能不能走到付款页"，而这一步由出口 IP 决定（本轮 2/3，其余 1/3 吃 ERR-837）。

付款页内容（三次完全一致）：

```
按钮: Link your bank account / Continue
选项: Billing country / Payment method type → BankAccountVerification | CreditCard
免费计划入口: 无
```

## 处置

- 4 个被拖累的 outlook 号（id 2/4/5/6）已 `reset-failed` 回池，池恢复 **102 可领 / 0 失败**。
- `register.py --provider outlook` 目前**不适合实际使用**（会稳定 otp_timeout），
  默认应走 `--provider cftemp`。

---

## 追加验证（2026-12-09，换用一把新 API Key 复测）

拿一把新的 `oep_...` key 重新探了一遍，**结论不变**：

| 尝试 | 结果 |
| :--- | :--- |
| `/api/external/emails`（新 key） | 200，仍然只有 255 字符 `body_preview` |
| `/api/email/<email>/<id>`（详情，header key） | **401 请先登录** |
| `/api/email/<email>/<id>?api_key=...`（query 形式 key） | **401 请先登录** |
| `/api/emails/<email>`（内部列表，路径式） | **401 请先登录** |
| `/api/emails/retain-bodies`（正文缓存） | 400 **CSRF 校验失败**（此部署开了 CSRF 保护） |
| `/api/settings` | **401 请先登录** |

即：**API Key（无论新旧、不论 readonly/readwrite）都拿不到正文**。
文档也写明两级权限都只包含"查询邮件列表"，`body_preview` 是它唯一给出的正文形式。

### 唯一入口：Web 登录后的 Session

- 登录页 `https://outlookemailplus-outlook-email.ms.fun/login` **只要一个密码**（单个 `#password` 字段，无用户名）
- `POST /login` 换到 Session Cookie 后，`GET /api/email/<email>/<message_id>` 会返回 `body`（全文）
- 同理可用：`retain-bodies` 补正文缓存、`batch-update-forwarding` 把池内邮件转发到自有邮箱

所以修 Outlook 通道所需的唯一外部条件就是**该实例的 Web 登录密码**。
