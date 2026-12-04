# ROADMAP / 未完成项（云浏览器改造版）

按优先级排列，每条都写清「为什么没做完」和「怎么做完」。

## 1. 越过 AWS 的 ERR-837（当前唯一阻塞）

**现象**：云浏览器链路完整走通到「提交姓名」，提交瞬间返回
`ERR-837 - Sorry, there was an error processing your request`，页面停在 `#/signup/enter-email`。

**已排除的变量**（2026-12-04 实测，见 `docs/KNOWN-PITFALLS.md` §2）：

| 变量 | 试过的取值 | 结果 |
| :--- | :--- | :--- |
| 公共临时邮箱域 | `007666.xyz` / `edu.007666.xyz` | ERR-837 |
| 自托管 CF 临时邮箱域 | `imhansiy.com` | ERR-837 |
| 真实邮箱 | `GeneSmith4982@outlook.com` | ERR-837 |
| 出口 | KERNEL stealth 默认出口 / `mode: direct` | ERR-837 |

**还没试的两件事**（这是下一步的重点）：

1. **信誉更好的自有域名**：把 `hansiy.net` 这类「已注册一段时间、有真实站点」的域
   加进自托管 CF 临时邮箱部署，或直接在自有域上做 Cloudflare Email Routing
   catch-all → Worker（`awsquick-2api` README 的「方式 A」）。
   * 需要改 Cloudflare 侧配置：worker 变量里加域名 + 该 zone 的 MX / Email Routing 规则；
   * 这是对线上域名的写操作，动手前要跟域名所有者确认，避免影响现有邮件。
   * CF 临时邮箱部署 v1.12.0 的 `/admin/domains` 路由不存在，`/open_api/settings`
     只读列出现有域（`007666.xyz`、`imhansiy.com`、`hansiy.edu.kg`、`edu.007666.xyz`、
     `edu.imhansiy.com`、`bpgpt.edu.kg`），加域要改部署配置而不是调 API。
2. **住宅/ISP 出口**：KERNEL 支持 `POST /proxies`（`residential` / `isp` / `custom`），
   但**多账号网关池里创建的代理资源不能被后续请求引用**（下一个请求会被负载均衡到
   别的账号，报 `400 proxy not found`）。要生效得用**单一账号**的 KERNEL 直连 key
   （`KERNEL_BASE_URL=https://api.onkernel.com`），或在网关侧支持按账号粘性路由。

补充可查项：`gpu: true`（需 `region=us-east` + headful）会去掉「无 WebGL」这一指纹差异；
把每次注册之间的间隔拉长到小时级；用真实 Chrome 的 profile 复用。

## 2. Skyvern 云浏览器作为第二条后端（阻塞在额度）

已备好对照实验脚本 [`scripts/skyvern_quick_signup.py`](../scripts/skyvern_quick_signup.py)：
同一套「填邮箱 → 姓名 → 停手」流程改由 Skyvern 云浏览器执行，用来分辨 ERR-837 是
「邮箱域信誉」还是「KERNEL 出口/环境」。

实测（2026-12-04）：Skyvern 代理网关**读接口正常**（`GET /v1/runs` 200），
但一切会消耗资源的路由（`POST /v1/browser_sessions`、`POST /v1/run/tasks`）返回
`402 Payment Required` → 随后稳定 `503 {"error":"SKYVERN_TOKEN_POOL_EMPTY"}`。
所以现在跑不了，需要先把 Skyvern 账户额度/网关 token 池恢复；恢复后一条命令即可复跑，
判定逻辑已内置（见 [docs/SKYVERN-PROBE.md](SKYVERN-PROBE.md)）。

## 3. 凭证导出（`export_only.py`）

上游用本地 Playwright 的 `ctx.route()` 拦截 `http://localhost:18080/**` 抓 OAuth code。
云浏览器里那个回环地址是**浏览器 VM 自己的 localhost**，本地拦截不再成立。两条可行改法：

* 轮询 `CloudBrowser.info()['url']`，等回调 URL 出现 `?code=`（需要授权页不要自动跳死）；
* 或在 VM 里 `exec_process` 起一个临时 HTTP 服务当回调端点，再从宿主读回。

现状：`export_only.py` 保留为显式「未移植」占位；导出请先用网关自带的
OAuth 网页授权（kuk-888/aws-quick2api 的 2 步向导 / Trash-Makers/awsquick-2api 手动导入）。

## 4. 控制台的邮箱池管理

`server/app.py` 已经：注册任务把 `--provider` 交给 `register.py`；`/api/mailboxes`
附带两条通道的 `stats()`（取不到不影响列表）。还没做的是「在控制台里建 CF 临时邮箱地址 /
领 Outlook 池号 / 回收」的按钮——现在靠 `mailpool` 的 CLI 或 `scripts/smoke_mail.py`。

## 5. 本地 Playwright 后端

本轮按需求**彻底移除**了本地浏览器路径（`requirements.txt` 不再有 playwright）。
若以后想在本地复现问题，可以在 `cloudbrowser/driver.py` 旁边加一个
`driver_local.py`（同样实现 `CloudBrowser` 的那套方法），用 `--backend local` 切换；
注意本地版会重新引入 Chromium 依赖与本地出口 IP。
