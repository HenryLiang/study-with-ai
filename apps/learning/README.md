# 学习后端 · 本机回放与通用 LLM 代理

[项目首页](../../README.md) · [代理层设计与账表示例](../../docs/engineering/llm-gateway.md) · [实施清单](../../docs/engineering/first-loop/delivery.md)

**P1 本地开发版 · 2026 年 12 月 24 日**　学习 API 和独立执行器使用同一份 PostgreSQL 数据。内部试跑使用虚构学习材料，固定题目回放用于验证控制流程。真实教学和在线费用单独验收，见[实施记录](../../docs/engineering/first-loop/delivery.md)。

## 准备两套本地数据库

以下命令在 `apps/learning` 执行。需要 Python 3.12、uv 和已启动的 Docker Compose。先执行 `uv sync --locked`。依赖版本见 [uv.lock](uv.lock)。

1. 在本机受保护的环境中设置 `P1_POSTGRES_ADMIN_PASSWORD`、`P1_DEV_DB_PASSWORD`、`P1_TEST_DB_PASSWORD`。三者互异，每个至少 16 位。建议用三次独立的 `openssl rand -hex 24` 生成并安全保存。凭据不进版本库或聊天记录。
2. 执行 `docker compose up -d --build --wait`。[本地配置](compose.yaml) 默认只监听 127.0.0.1 的 55433 端口。若冲突，启动前设置 `P1_POSTGRES_PORT`，并同步修改下面的连接端口。健康检查实际验证两个角色的登录。
3. 为应用设置 `DATABASE_URL`，为测试独立设置 `TEST_DATABASE_URL`。都使用 PostgreSQL 连接串。可用 `postgresql://角色:密码@127.0.0.1:55433/库名` 的形式，密码特殊字符按 URI 规则编码。开发角色与库名均为 `study_p1_dev`，测试角色与库名均为 `study_p1_test`。只在启动数据库时使用管理员凭据。运行进程只需各自的连接串。
4. 停用时执行 `docker compose stop`，重新启动用 `docker compose start`。[初始化 SQL](scripts/001-p1-init.sql) 只在空数据卷首次启动时执行。修改环境变量不能重置已有数据库密码。重启和升级时保留数据卷。

## 启动 K1 回放

1. 在配置了开发连接串的终端运行 `uv run --locked python -m learning.migrate`。空库依次应用 [001 学习状态](migrations/001_learning.sql)、[002 调用账本](migrations/002_ledger.sql)、[003 K1 真实带学](migrations/003_live_k1.sql)和 [004 被取代提问暴露清理](migrations/004_superseded_ask_exposures.sql)。已有 P1 数据库按历史顺序应用尚未登记的 003、004。004 只把已取代 `ask` 的未交付 `requested` 暴露终结为 `failed`，不改写已固化的答卷、评估或断言。再次运行时已登记项目会跳过。执行前核对全部已应用文件的 SHA-256 与历史顺序，校验失败会返回错误码及文件名。后续变更通过新增迁移完成。
2. 执行 `uv run --locked python -m learning.user` 创建本地测试身份。输出的 token 只展示一次，后续请求使用同一份 Bearer 凭据。数据库只保留令牌摘要。该命令每执行一次都会新建一个身份，恢复学习时无需重建。
3. 启动 [API](learning/api.py)，执行 `uv run --locked uvicorn learning.api:app --host 127.0.0.1 --port 8000 --no-access-log`。服务只供内部本机验收。使用自己的 HTTP 客户端，认证方式选择 Bearer Token，请求正文类型选 JSON。
4. 在同一目录打开另一个终端，配置同一开发连接串，执行 `uv run --locked python -m learning.worker` 启动[执行器](learning/worker.py)。如需分步观察，先提交请求，再执行 `uv run --locked python -m learning.worker --once` 处理当前可领取的作业。

### 用一次学习目标检查进度

|操作|应看到什么|
|---|---|
|向 `POST /v1/goals` 提交 `{"event_id":"demo-1","text":"大模型预测错了为什么还能进步？"}`，重复一次|两次均为 202，目标号、运行号和接受时版本相同。改文字但沿用事件号返回 409|
|用返回的编号查询 `GET /v1/goals/{goal_id}/runs/{run_id}`|执行器提交后为 committed。重复读取不会生成第二道题|
|查询 `GET /v1/goals/{goal_id}`|模式为 replay，首题出现在 current_task。提交下一事件前用这里的 revision，创建请求返回的是旧版本|
|按[事件契约](../../docs/engineering/first-loop/contracts.md)保存草稿、暂停和继续|草稿初始版本为 0。重启后用原凭据读取同一目标，核对题号、草稿文本与版本|
|交卷后查看 latest_attempt，再发送 correct|使用本人最近一次提交的 attempt_id。已记录的原答保留，过期结果不能覆盖更正|
|运行失败后重新读取目标快照|retryable_run 提供当前可恢复的运行编号，用快照中的 revision 和该编号提交 retry。若已接受新的学习事件，旧失败运行不再支持重试|
|结果页换题或复核（`ask` + 可选 `intent`）|`ask` 载荷除 `text` 外接受可选 `intent: "advance"` 或 `"recheck"`（缺省为普通答疑，严格拒绝其他额外键与非法值；`change_goal` 不接受 `intent`）。普通答疑保留原帮助暴露与模型/回放答疑流程；显式 `intent` 是用户点击结果页换题入口，不新增 `learning_help_exposures`：`recheck` 产出 `purpose=recheck` 复核题，`advance` 产出 `purpose=followup` 练习，新题草稿为空、`help_state` 为 `none`。Replay 由回放执行器按目标内未见变式分配；Live 直接从已核 `k1.CATALOG` 选未见过变式（优先换方向）提交，不调用模型；无未见过变式时沿用 `no_unseen_variant` 待复核保持。暂停目标返回 409 `goal_not_active`，任务或版本不符返回 409，跨身份返回 404，幂等键与 `retry` 规则不变|

每次新操作使用新的 event_id，网络重试沿用原请求。只读请求不会执行作业。进程中断后等租约到期再启动执行器，或让常驻执行器自动接管。[端到端验收](tests/test_http_smoke.py)会在独立测试空间启动真实 HTTP 服务和子进程，用完自动退出。

## P2 真实 K1 联调与用量核算

沿用上述五个接口。在线模式使用供应商的最新 Flash。每个新目标固定本次模式、供应商和计价配置，用 `replay` 模式启动即可继续固定题目回放。

- DeepSeek 使用 `deepseek-flash`。API 进程设置 `LEARNING_MODE=live` 和 `LEARNING_PROVIDER=deepseek`，并按北京时间配置 `LEARNING_DEEPSEEK_TIER=peak` 或 `offpeak`。API 凭据 `DEEPSEEK_API_KEY` 仅注入执行器。已完成一次[线上独立试学复验](../../docs/engineering/first-loop/p2-k1-deepseek-closure-2026-12-24.md)。
- Kimi 产品目标模型为 `kimi-k3.2-flash`。在确认开放平台产品账户具备 Flash 可用权限后，才为 API、执行器和试学入口设置 `KIMI_FLASH_API_ENABLED=1`，并只为发起请求的执行器配置 `MOONSHOT_PRODUCT_API_KEY`。现有 Coding Plan 的 `MOONSHOT_API_KEY` 仅用于 Kimi Code。`LEARNING_KIMI_CACHE_TTL` 默认 `5m`，也可设为 `1h`。当前 Kimi 产品请求默认关闭。[开放平台接入条件](https://platform.kimi.com/docs/guide/kimi-k3-2-flash-quickstart)

限量联调命令使用独立的 `TEST_DATABASE_URL`。在确认该测试窗口的 DeepSeek 计费档后，将 `<tier>` 替换为上述有效值。成功通过预检后才会在单独的随机 schema 中提交虚构作答，报告在清理前生成。需要落盘时可用 `--output` 指定新文件。

```bash
uv run --locked python -m learning.live_probe --provider deepseek --deepseek-tier <tier> --execute
```

Kimi Flash 的产品权限与可用性确认后，可在同样的隔离测试环境执行 `uv run --locked python -m learning.live_probe --provider kimi --execute`。缺少开启确认时，新建 Kimi 在线目标返回 `503 kimi_flash_unavailable`。已有目标仍可读取，执行器缺少确认或专用产品凭据时会在发送前阻断，试学命令在连接测试库前以相同错误码退出。历史 Kimi 目标恢复后沿用已选供应商和档位。固定回放和历史用量按各自原记录查询。

试学报告包含公开学习状态、归一后的 token、目录价估算及待核记录。Kimi Flash 的完整产品费率待核，有效用量可单独记账，金额字段留空并计入费用待核笔数。即使教学跑通，试学命令仍会因费用待核而以非零状态退出。Pro 历史费率供旧账本查询。实际扣费金额须在供应商账单侧对照，核对方法见 [P2 实施基线](../../docs/engineering/first-loop/p2-k1-live.md)。

## 模型调用与账本

受信后端可将 [PostgresLedger](llm_gateway/pg_ledger.py) 以 `ledger` 参数注入 [Gateway](llm_gateway/gateway.py)。它使用[迁移 002](migrations/002_ledger.sql)，每次预留和结算独立提交，重启后仍能发现未完成的尝试。未注入时继续使用 SQLite，适合原有离线测试。两种存储分别记账，不自动合并历史记录。当前提供非流式 Chat Completions，真实供应商账单仍需核对。

### 代理接口速查

|入口|用途|
|---|---|
|[Gateway](llm_gateway/gateway.py)|传入独立账本文件路径 db_path。测试可替换 transport、env 和 clock。使用结束关闭连接|
|Gateway.chat|指定 user_id、provider、purpose、logical_id、attempt_id 和 messages。返回供应商响应、用量、分项费用和耗时|
|get_user_attempts|按 user_id 取明细，支持起止时间与分页|
|get_user_summary|按 user_id 合并该用户全部供应商消耗|
|get_user_provider_summary|按 user_id 取各供应商分组|
|get_platform_provider_summary|受限的内部管理查询。按供应商汇总当前账本的全部调用|

所有查询可指定 start、end，建议使用带时区的 UTC 时间。区间包含 start，不含 end。统计调用总数 calls、费用未知数 unknown_count 和各项总和。total_cost_nano 是已知成本之和，除以十亿得到人民币元。若 unknown_count 大于零，金额尚不完整。查看单笔状态、错误代码和价格档位时使用明细。

|返回字段|如何使用|
|---|---|
|prompt_tokens、completion_tokens、total_tokens|总输入、总输出、两者合计|
|uncached_tokens、cache_read_tokens、cache_write_tokens|拆解输入，三项之和等于总输入|
|reasoning_tokens、safety_tokens|已报告的输出子项。对应 reasoning_unknown_count、safety_unknown_count 说明多少次未报告，不能再累加进总输出|
|cost_uncached_nano、cost_cache_read_nano、cost_cache_write_nano、cost_output_nano|四项费用相加等于 total_cost_nano|
|unknown_count、in_flight_count|费用待核数、未结束尝试数。前者已包含后者，不能重复统计|

## 调用约定

- DeepSeek 使用 provider 值 deepseek，服务端提供 DEEPSEEK_API_KEY，按[定价规则](../../docs/engineering/llm-gateway.md)明确传入 tier 为 peak 或 offpeak。
- Kimi 使用 provider 值 `kimi`。发出产品请求前按上文确认 Flash 可用性和按量产品凭据，`cache_ttl` 可为 `5m` 或 `1h`。
- 用户标识来自认证上下文。purpose 只传固定用途代码，逻辑号及尝试号使用不含个人信息的唯一标识。消息和返回体仅供教学模块处理，不得打印完整请求、返回值或密钥。账本放在仓库之外的受控目录，测试和生产使用独立路径。
- 相同 attempt_id 拒绝重发。遇到超时或连接中断先检查原尝试，通过新的 attempt_id 重试并保留 logical_id。模型传输成功后仍要由教学模块检查内容与证据，不能拿模型响应状态判断学习成果。

## 离线验收

在本目录运行 `uv run --locked python -B -m unittest discover -s tests -v`。必须检查专用测试库已配置且 PostgreSQL 集成项未跳过。当前完整回归为 **222 项**（原 216 项 + 新增 [test_workbench_advance_intent.py](tests/test_workbench_advance_intent.py) 6 项），包含被取代 `ask` 的首次独立作答、同指纹扩散、运行中迟到交付、004 历史数据清理以及显式 `ask` 换题/复核 `intent` 的无曝光推进、零模型调用、分类一致、幂等/版本/暂停/归属守卫与目录耗尽保持。仅运行原有的 SQLite 测试可用 `python3.12 -B -m unittest discover -s tests -p test_gateway.py`。测试使用模拟传输和虚构记录。评估线上能力前，需单独核实账户模型可用性、实际回执、价格时段和账单。

新增供应商时从[适配器定义](llm_gateway/providers.py)开始，明确请求构造、支持的模型与费率，补齐[用量校验与定价](llm_gateway/pricing.py)及[跨供应商测试](tests/test_gateway.py)。[账本](llm_gateway/ledger.py)只接收规范化字段。
