# Skyvern 云浏览器对照实验（进行中）

目标：把同一套 AWS Quick 注册流程交给 **Skyvern 云浏览器**再跑一遍，用来分辨
KERNEL 环境上复现的 `ERR-837` 到底是「邮箱域信誉」还是「浏览器出口/环境」。

## 脚本

```bash
python3 scripts/skyvern_quick_signup.py --provider cftemp --domain imhansiy.com \
        --env-file /home/ubuntu/projects/re-workspace/.env
```

做的事：
1. 用 `mailpool` 取一个 CF 临时邮箱；
2. `POST /v1/browser_sessions` 建一个 Skyvern 云浏览器会话（后续 task 共用，登录态保留）；
3. 下发第一个 task：填邮箱 → `Continue with email` → 若出现 `Enter your name` 就填姓名并
   Continue → **遇到验证码/手机号/信用卡字段立即停手**；
4. 用 `data_extraction_schema` 收回 URL、页面文本、`step_reached`，脚本据此判定：
   * 文本里出现 `err-837` → Skyvern 环境同样被拒（说明是邮箱域/账号信誉问题）；
   * 出现 otp/code/verify → Skyvern 过了姓名步（说明 KERNEL 的出口/环境是被拒主因）。

## 实测进度

| 时间 | 动作 | 结果 |
| :--- | :--- | :--- |
| 2026-12-04 18:49 | 探测网关 `/v1/browser_sessions`、`/v1/runs` | 200，网关可用（`server.007666.xyz/api/proxy/skyvern`） |
| 2026-12-04 18:52 | 跑探针 → 建会话 | `HTTP 402 Payment Required`（上游额度/账单） |
| 2026-12-04 18:55 | 复探（organizations / credits / browser_sessions / run/tasks） | `503 SKYVERN_TOKEN_POOL_EMPTY`：网关没有可用于新请求的 token，「请检查账户状态或等待冷却结束」 |

**结论：当前无法执行 Skyvern 对照实验**——不是脚本问题，是 Skyvern 代理网关侧
没有可用 token/额度。恢复后同一条命令即可复跑，判定逻辑已写在脚本里。

## 恢复后怎么继续

1. 先探测：`GET {SKYVERN_BASE_URL}/v1/browser_sessions` 返回 200（不是 402/503）；
2. 再跑上面那条命令；脚本会打印每一步的 URL / 页面文本 / `step_reached`；
3. 若 Skyvern 过了姓名步，继续在同一 `browser_session_id` 上追加 task：
   用 `mailpool` 取验证码 → 让 Skyvern 填码 → 再按坑 K2 在密码页填完就走 →
   最后去 `aws.amazon.com/quick` 点免费试用（这一步可以整段交给一个 task）。

## 顺带确认的账号状态

- `/v1/runs` 里有历史 run（最早 2026-10-13，状态 terminated），说明这个网关账号以前
  跑过任务；当前是额度/token 层面的不可用，不是 key 无效（key 无效会是 401）。
