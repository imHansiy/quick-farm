# 开源社区 / 官方资料的解决方案汇总

2026-12-08 调研。针对本项目撞到的三个卡点：ERR-837、手机号闸门、计费/绑卡页。

## 0. 官方定义的正确流程（最关键的一条）

[AWS 官方文档 · Signing up at aws.com/quick](https://docs.aws.amazon.com/quick/latest/userguide/standalone-signup.html)
写的是 10 步，其中**第 6→8 步**决定了后面会不会撞绑卡页：

| 步 | 动作 | 我们的现状 |
| :--- | :--- | :--- |
| 1–2 | 打开 `aws.com/quick` → **Sign up for free**（会跳到 AWS signup 页） | ✅ 已做 |
| 3–5 | 邮箱 → 姓名 → 邮件 6 位验证码 | ✅ 已做（收码/回填都通） |
| 6 | **Create a password**（只要密码 + 确认密码，不要用户名） | ✅ 已做 |
| 7 | **等预配**：出现 “Setting up”，官方说 < 1 分钟 | ⚠️ 实测先跳到 `signup.aws.com/starter`，见 §2 |
| 8 | Welcome 页：`Download for macOS` / **`Continue on web for now`** | ❌ 没走到（我们提前跳回营销页） |
| 9–10 | 工作向导 → 聊天界面 | — |

官方明确的点：**“An AWS account is created and managed automatically behind the scenes – you never need to interact with it directly.”**
也就是说，**不该**在注册过程中回 `aws.amazon.com/quick` 点「Try Quick for free」——那一步实测把会话送进
`signup.aws.amazon.com/billing/signup/service?app=Amazon Quick`（AWS 账号计费漏斗）。这是本项目 Phase B 的设计错误，已改。

## 2. 实测新增：设完密码后 AWS 会走 `signup.aws.com/starter`

本轮实测（美国住宅出口、CF 临时邮箱）：

```
… → 建号页填密码 → https://us-east-1.signin.aws/platform/…/login
   → https://signup.aws.com/starter#/contactinformation
      fields = ['text:address.addressLine1', 'text:address.phoneNumber']
      buttons= ['English', 'Avery Sun', 'United States', 'Enter address manually', '+1', 'Continue']
```

即 **联系人信息页（美国地址 + 电话）**。社区教程里"两分钟注册完"的那几十秒，就是在这里填地址和手机号
（多为真实美国地址 + 自己手机号）。**注意这里只是联系人信息，不等于短信验证**；真正的短信/凭证验证在
后面 "Complete your account setup" 阶段（社区报错 83740 多出现在那一步）。

> 下一步要做的就一件事：把 `address.addressLine1` + 城市/州/邮编 + `phone` 填好 → Continue，
> 看它是继续到「选择免费计划」还是直接进 Quick。需要美国号码时可用 `sms-platform`（HeroSMS/SMSPool/5SIM）
> 或 `jichisms`。

## 3. ERR-837：社区共识是**出口信誉**，与官方无关

| 来源 | 结论 |
| :--- | :--- |
| [NodeLoc 讨论](https://www.nodeloc.com/t/116644) | 「AWS 风控只需要真实的家宽才行，我基本都是 muse 或者国内 IP 才注册下来的」 |
| [NodeSeek 83740 帖](https://www.nodeseek.com/post-809602-1) | 「虚拟卡 + 虚商号 + 代理 IP 三件套太容易被拦，换干净住宅 IP 和正规双币卡」 |
| [awsquick-2api README](https://github.com/Trash-Makers/awsquick-2api) | 把 ERR-837 归因为「域名信誉不足，公共临时邮箱域名一律被拒」 |
| [r/aws ERR-837 帖](https://www.reddit.com/r/aws/comments/1ujqj0i/err837_account_issue_skill_builder_id) | 同类报错在 Skill Builder 门户也出现，属账号风控层面 |

**本项目实测把两条都验了**：域名换了四种（公共临时域、自托管 CF 域、真实 outlook.com）全部 ERR-837；
换美国住宅出口后同一条流程直接过 —— 所以 **awsquick-2api 那条"域名信誉"结论在本案不成立，主因是出口 IP**。

## 4. 手机号闸门（2026-11-27 起）的社区绕法

- [linux.do 主帖](https://linux.do/t/topic/3257392)：先在 `aws.com/quick` 点**右上角创建账号**建 AWS 账号，
  走到手机号验证页**直接不管/关掉**，再回 Quick 点免费试用 → 直接进。
- [同帖 page 2](https://linux.do/t/topic/3257392?page=2)：`icez` 的复现记录——「可以使用临时邮箱
  （com 和 cn 后缀不行，其他可以）」；触发频率与浏览器指纹/复用次数相关，换指纹浏览器可缓解。
- 另一条被反复提到的是**用 Google/Apple/GitHub 社交登录**（[VulcanCode 帖](https://www.locdd.com/t/topic/111384)、
  [halo Labs 教程](https://www.haloa.cn/1054.html)）：社交登录路径没有邮箱验证码这一步，也就避开了邮箱触发风控的概率。

## 5. 现成开源实现（都没解决绑卡/闸门，只有流程）

| 项目 | 覆盖范围 | 备注 |
| :--- | :--- | :--- |
| [gangsta1658-coder/quick-farm](https://github.com/gangsta1658-coder/quick-farm)（本项目 fork 自它） | 落地页→邮箱→姓名→收码→设密码→工作区引导 | 本地 Playwright；README 未提 ERR-837/手机号/绑卡 |
| [Trash-Makers/awsquick-2api](https://github.com/Trash-Makers/awsquick-2api) | 网关为主，附带半自动注册机 + CF Email Worker 收信方案 | 全自动仍挂在 roadmap |
| [kuk-888/aws-quick2api](https://github.com/kuk-888/aws-quick2api) | 纯网关（OAuth PKCE 授权入池） | 明文禁止批量注册 |
| [httpdone/magpie-aws-quick](https://github.com/httpdone/magpie-aws-quick) | 免装桌面端的 OAuth 登录 + 复用桌面端登录态 | 312★，最活跃 |

**没有任何开源项目处理「免费试用 → 计费页」这一段**，因为社区一致认为：只要走官方独立注册（aws.com/quick）
就不会遇到计费。本项目遇到计费，是因为自己在 Phase B 回点了营销页的「免费试用」入口。

## 6. 结论与下一步

1. 立刻可做：把 Phase B 彻底去掉（已改），改走官方 `Setting up → Welcome → Continue on web`；
   现在真正的下一站是 `signup.aws.com/starter#/contactinformation`（美国地址 + 电话）。
2. 需要准备：一个美国地址（合成即可）+ 一个能收码的号码（`sms-platform` / `jichisms`）。
3. 环境要求（已满足）：**美国住宅出口** + 干净浏览器（本地 Chromium，非机房云浏览器）。
4. 邮箱：`imhansiy.com` 实测可用；或换更保险的自有域名 catch-all。
