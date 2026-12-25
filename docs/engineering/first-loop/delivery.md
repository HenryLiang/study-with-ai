# MVP 工程实施清单 · 从 K1 到真实续学

**实施记录 V0.5 · 2026 年 12 月 25 日**　[项目总览](../../../README.md) · [技术选型](../../decisions/d024-mvp-stack.md) · [事件契约](contracts.md) · [验收场景](README.md) · [模型评测](model-evaluation.md) · [本地运行](../../../apps/learning/README.md)

## 第一个交付目标

用户输入「我想弄明白大模型训练里，预测错了为什么还能进步」。导师根据用户的解释决定先讲、先问还是直接验证。用户能在新题上独立说明目标概率和损失的关系。关闭应用、重启后，仍能看到自己的解释、获得过的帮助以及下一步。先交付这个小目标，逐步增加修改参数、订单实践与更正后返回。

### P0 启动前的环境快照

|检查项|本次观察|对开工的影响|
|---|---|---|
|前端|Node.js 26.1.0、npm 11.13.0 可执行|建项时锁定运行版本和依赖，复查干净安装及构建。当前没有产品前端工程|
|后端|Python 3.12.12、3.14.2 与 uv 可用|建议 3.12 建独立环境。原有两组离线验证在 3.12 下共 13 项通过|
|数据库|psql 18.4 可执行。默认回环端口 5432 无响应，当前 Docker 服务无法连接|联调前建立隔离的 PostgreSQL 开发库和测试库，先测迁移、连接和重启。客户端版本不能证明服务端可用|
|模型|本次终端未见 DEEPSEEK_API_KEY、MOONSHOT_API_KEY|分别验证 DeepSeek 与 Kimi 的实际请求、用量和账单。不能借用编程工具登录态|
|代码与审计|本地 Kimi Code 2.11.0，项目已有[分工规范](../../../AGENTS.md)|全部编码和单测委派 K3.2 Flash、max。Codex 确定范围、独立检查实际变更、复跑测试和验收|

上述为一次环境观察，不能代替后续连通性检查。首测仅绑定本机，使用虚构订单。首次开放外部用户前另行评审身份、部署与资料处理。

## 工作包与验收

|编号|前置|交付状态与范围|证据或完成条件|
|---|---|---|---|
|P0 选型验证|现有教研标准|K1 盲评工具和离线审计已交付，同题真实模型对照待开展|下方 P0 审计记录 · [盲评工具](../../../tools/model-eval/README.md)|
|P0.1 通用代理|[D025](../../decisions/d025-llm-gateway.md)|代理与个人、供应商用量汇总已交付，真实供应商对账随对应试验验收|[代理验收](../llm-gateway.md)覆盖双用户、重试、缓存、未知量、价格版本和重启|
|P1 状态基础|技术方案评审|本机通过，包含身份隔离、目标、事件、草稿、停点、账本和执行器恢复|后端 116/116，通过空库与重复迁移、双账户负例、事件冲突和真实进程中断恢复。详见下方 P1 审计记录|
|[P2 真实带学](p2-k1-live.md)|P0.1、P1、首个供应商可用|DeepSeek 已验收，Kimi 产品 API 阻塞|[DeepSeek 验收与 Kimi 阻塞](#p2-验收与供应商状态)|
|P3 工作台|P1、P2 的接口与首个供应商可用|本机单目标试用已交付，Orca 事项 #4 已关闭|[真实在线终验 16/16 与待核项](#p3-真实在线终验与本机交付)|
|P4 真实闭环验收|P1–P3|已有 P1 进程恢复及 P3 浏览器恢复的分项证据，待完成真实模型下的全链重启续学验收|[P4 完成标准](#下一步与完成标准)|
|P5 扩展|P4|待验收 K2 参数实验、K3 订单项目和非 AI 主题通用性|原项目复核后回到原实验编号与草稿，完成 [L04–L06、L09](README.md#6-验收清单)及 [PRD E07](../../product/mvp-prd.md#11-mvp-端到端验收场景)|

P1–P4 形成第一项可自己使用的体验。模型对照可与主链开发并行。未接通第二家不妨碍首家内部验证，不能据此宣布选型胜出。

### 2026 年 12 月 23 日 · P0 离线审计记录

- 本地 Kimi Code 使用 K3.2 Flash、max 完成[盲评工具与测试](../../../tools/model-eval/README.md)。Codex 审查发现初稿会把格式合格但结论有误的一轮标为通过，已交回修正。
- 独立复验时，8 条中 5 条正确、2 条误放行的反例按预期失败。7 条正确、1 条误拒绝的反例也按预期失败。两组都保留实际输入计量。这里使用的是单元测试构造的响应。
- Python 3.12 下新工具 18 项、原有实验和证据 9 项、补充 K1 4 项均通过。已核对导出 8 条盲题和三档费用。未调用真实教学模型，未验证在线作业或数据库，P0 真实对照待执行。

### 2026 年 12 月 23 日 · P0.1 代理与成本审计

- 首轮 [DeepSeek 与 Kimi 代理](../../../apps/learning/README.md)已提供后端内部接口、SQLite 文件账本、分用户和供应商的明细与汇总。模型盲评工具同步加入 Kimi 标价。
- 修正了 DeepSeek 命中与未命中字段同时出现的解析、时段边界、缓存写入档位覆盖和重复结算问题。HTTP 失败但用量有效时保留费用，缺失用量留待核。
- 初稿重定向测试只拦截 HTTP，曾尝试向 DeepSeek 的 HTTPS 地址发送固定测试文本 hello 和假密钥。已修正模拟传输并加入全局 DNS 和 socket 阻断。未使用真实 API 凭据或用户内容。
- 复验覆盖关库重开、四次模拟调用的双向汇总、并发同号请求、错误回执、计价版本和隐私。详见[对账口径](../llm-gateway.md)。真实账户授权、自动时段日历、PostgreSQL 落库、供应商实账对照仍待联调。

### 2026 年 12 月 23 日 · P1 数据库和用量核算

- [独立开发和测试库](../../../apps/learning/compose.yaml)在全新数据卷上完成构建，PostgreSQL 18.7 两个非管理员角色分别连接自己的库成功，双向跨库连接均被拒绝。首次文件挂载启动较慢，改为镜像内复制初始化文件，健康检查分别验证两次数据库登录。修复无效密码退出码为零的问题。
- [PostgreSQL 账本测试](../../../apps/learning/tests/test_pg_ledger.py)首轮发现隔离测试空间未执行迁移，补齐后发现无时区日期和安全 token 缺失数两条错误预期。修正后 16 项通过，原 SQLite 代理 39 项通过。无时区日期按 UTC 解读，明确报告为零的子项不计入缺失数。
- [四笔模拟调用](../llm-gateway.md)合计 14,600 个已知 token、41,880,000 纳元和 1 笔待核。按用户或供应商分别汇总得到相同结果。未使用供应商真实回执，未确认在线价格和实际扣费。

### 2026 年 12 月 24 日 · P1 状态基础审计

本轮采用 Python 3.12、FastAPI、PostgreSQL 18.7、独立执行器与固定 K1 回放。开发与测试使用不同角色和库。编码及测试由本地 Kimi Code（K3.2 Flash、max）承担，Codex 独立实测并复跑回归。

**P1 通过本机验收。** 后端全量回归 116 项全部通过，含 PostgreSQL 集成和真实进程故障恢复，无跳过。原有评测工具和教研校验另有 31 项全部通过。在后端目录配置专用测试库后，执行 `uv run --locked --offline python -B -W error::ResourceWarning -m unittest discover -s tests` 可复现后端回归。当前锁定的 Starlette 测试客户端有一条关于 HTTP 客户端依赖的弃用提示。

|验收项|实现与实测证据|
|---|---|
|迁移和工程环境|001、002 两次迁移校验均成功。首次实施生成 14 张表，锁文件与离线依赖安装可复现。恢复 001 原始字节后，旧开发库已有的 3 个目标、1 条原答、2 个身份全部保留|
|身份与私有状态|随机 Bearer 令牌只保存摘要。五个学习接口约束所属用户和目标，陌生用户读取他人目标及运行返回 404。开发与测试角色双向跨库连接均被拒绝|
|事件去重和版本控制|同一用户重复提交目标返回原目标号、运行号和接受时版本。改变请求内容复用事件号返回 409。学习版本与草稿版本分别推进|
|作业故障恢复|执行器领取真实作业后终止，新进程在租约到期后接管原运行。并行执行器、迟到提交和版本冲突均由独立 PostgreSQL 回归覆盖|
|记忆与更正|关闭 API 并重启数据库后读取原题和草稿。旧开发库的运行案例在版本 9 仍保留原话、已更正标志及复核停点。学习者接受新事件后，先前失败作业不能覆盖最新安排|
|失败后的继续入口|手动制造首题失败时，快照提供 retryable_run。随后提交新问题，重试旧失败运行返回 409，快照仍保留新问题的待运行编号，执行后目标由版本 2 进入 3 并生成首题|
|用量账本|PostgreSQL 与离线 SQLite 具有同一使用口径，记录输入、输出、缓存、可取得的推理及安全子项，支持分用户、分供应商汇总和待核记录|

修复记录

- 恢复已经应用的 001 迁移的原始 SHA-256，采用目标事件的接受版本确定最近一次作答。新增迁移在执行前校验已登记文件，修改或遗漏历史文件会在新迁移写入前失败；不需要重建已有数据库。
- 事件信封要求显式传入教学版本。更正无需等待评价完成，直接关联最新原答。已有任务的暂停、继续与草稿保留，以及首题尚未生成时暂停再继续均有测试。
- 当前版本的失败运行可恢复。旧失败运行的重试会因版本或任务依赖失效被拒绝。跨目标重复题的帮助状态仍按该用户历史暴露记录判定，旧题帮助文本不会自动展示。
- 第一轮完整回归发现测试模式缺少迁移、错误使用元组行记录、响应解包及测试账号隔离等问题。逐项交回修正并保留负例断言。

真实教学、独立能力达标、真实供应商账单和生产身份体系属于后续验收。P1 的方向核对和理由待核状态仅用于验证教学流程。

## P2 验收与供应商状态

**DeepSeek 独立学习闭环与用量对账通过。** 更新 Flash 策略后，`deepseek-flash` 用三笔 HTTP 200 请求完成独立出题、理由评估和交卷后换题。应用记录一份无提示答卷，方向与理由均通过，保存为独立表现。19 项检查全部通过，三笔回执与应用账本逐笔一致。共 2,006 token，空闲档目录价估算 **¥0.000910600**。[P2 验收记录](p2-k1-live.md#flash-策略更新后的线上验收--2026-年-12-月-24-日) · [逐笔复验报告](p2-k1-deepseek-closure-2026-12-24.md#更新-flash-策略后的线上复验)

**DeepSeek 历史试学实扣已核到小时。** 据 Orca 事项 #1 的 e19、e26–e27，业主提供的官方 CSV 与 12 月 24 日应用 10 笔试学账本（¥0.00908316）已核对，官方合计实扣 ¥0.00910716，其中 ¥0.000024 为另 1 笔与当天直连测试相符的请求。18:00–19:00 的 3 笔与账本金额、缓存及分项 token 一致。上面的逐笔报告反映了取得 CSV 前的账单状态。事项 #2 已完成独立 QA，其中 23:06 的另一次复验账单待核。

**Kimi 产品 API 阻塞。** 据 Orca 事项 #3 的 e70、e74–e76，业主已批准暂停，等待 `kimi-k3.2-flash` 开放平台访问权限与本机产品 Key。Coding Plan 已直测可用，开放平台只读预检返回 401，产品侧付费模型调用为 0。目录费率已公布，应用尚待补齐 Flash 计价配置。Orca 已安排 2027 年 1 月 1 日一次性提醒复查权限。业主提出的后续默认 LLM 切换以产品 API 可用为前提，当前配置切换待办。脱敏预检报告附在事项 #3 的 e70。

## P3 工作台第一版 · 本机带学回放

K1 单目标工作台位于 `apps/web`，采用 React、TypeScript 和 Vite。本机 API 提供身份校验、目标、公开题面、草稿、进度和运行状态。桌面显示目标与地图、活动及导师三栏，窄屏先呈现活动，可展开导师和地图。[本机运行说明](../../../apps/web/README.md)

独立浏览器验收在隔离 PostgreSQL、真实学习 API 与回放执行器上进行。390px 视口下可展开两侧面板、填写理由、保存草稿和交卷，页面没有横向溢出。提交后刷新能读回原答和结果，数据库只有 1 条提交事件、1 份答卷及 1 条回放评估。更正原答后，页面显示新复核题、空白草稿和已撤回的旧依据。

用第二个本机身份经同源代理读取前一身份的目标和交卷运行，两次均返回 404。清除身份后，第二身份进入工作台时不显示前一身份未提交的新目标草稿。独立运行 `npm test` 通过 18 项，`npm run build` 通过。本节验收范围为本机回放与前端契约。浏览器内的真实模型带学、P4 重启续学验收另行记录。

## P3 在线 QA 后的前端修正 · 2026 年 12 月 24 日

独立 QA 使用受控临时 PostgreSQL、隔离浏览器和 3 笔真实请求上限，完成 DeepSeek Flash 出题、草稿、交卷与独立评估。该轮真实导师选择 `teach`，因此页面展示讲解并保留原题；这是 P2 已允许的合法分支，不是请求失败或重复计费。**自动安排后续题只属于 `assess` 分支；`teach` 对应先讲解，之后由用户显式继续。**

前端修正以快照 `latest_attempt` 为已确认原答基线，只在当前题、当前版本且全文一致时清理本地未保存状态。交卷在途期间改写成的新文本继续保留并随刷新恢复；网络未知后的原幂等键确认和 409 后显式重试沿用现有入口。若当前原答已有有效独立依据而导师先讲解、未自动换题，活动区显示独立完成状态与“继续：换一道 K1 题”。只有用户点击才复用现有 `askTutor` 发出 `ask`，两处换题按钮共享单飞锁和活跃运行全周期防重；快照、刷新和结果展示不额外请求导师。

本次工程回归新增同题原答清理、在途改写刷新恢复和手动换题防重复用例，`tsc --noEmit --incremental false` 与 20 项 Vitest 通过。隔离生产构建也在独立临时 PostgreSQL、真实学习 API 和离线 `FakeTransport` 下完成浏览器验证：原答受理后未保存键清空，在途新输入经两次刷新保留，点击前无 `ask`，点击后仅 1 条 `ask`，随后 `assess` 换到第二题且完成提示消失。全程 4 笔模型调用均为离线替身，未访问真实供应商；临时页面、进程、容器、数据卷和凭据文件已清理。

2026 年 12 月 25 日独立 QA 又复现了跨设备草稿版本边界：另一设备显式保存使 `draft_revision` 0→1 后，已打开页面的原答匹配分支吞掉新草稿并滞留旧版本。后续修正给原答确认分支增加 `task.draft_revision === slot.baseDraftRevision` 约束；干净槽采用服务端新草稿并更新基线，本地脏槽保留新输入并显示冲突，版本不变时继续保持原答确认态。新增三条 Vitest 覆盖这些分支及后续按 rev=1 保存，当前 `tsc --noEmit --incremental false` 与 23/23 Vitest 通过，仓库外隔离生产构建通过且未替换 `apps/web/dist`；跨设备真实 API 浏览器复现脚本仍由独立 QA 复验后再安排发布。

2026 年 12 月 25 日真实 DeepSeek 终验另发现被取代 live `ask` 的暴露滞留。根因有两段：运行取代只更新 `learning_runs`，未终结 `requested` 暴露；交卷又先读取帮助、最后才取代旧运行，导致首次独立作答固化 `unknown`、强制 `review` 并沿 `condition_fingerprint` 扩散。修正后，接受事务在交卷取证前原子终结旧运行及其未交付暴露，worker 的条件取代路径使用同一清理；`failed` 仅表示明确未交付的非激活终态，真正交付不确定仍为 `unknown`，已交付帮助仍计辅助。新增 004 数据迁移清理历史滞留行，但不改写既有答卷、评估或断言，历史误判如需更正必须另行审计。

手动换题的 `event:ask` 锁现覆盖 HTTP 在途与受理后的 `received` / `running` 全周期。控制器同时依据快照和已受理运行类型阻止重复 `ask`，两处入口禁用；明确 503 且没有活跃运行时仍可重试。后端完整回归 **216/216**、前端 **24/24 Vitest**、`tsc --noEmit --incremental false` 和仓库外生产构建通过。隔离真实 Chrome + 学习 API + PostgreSQL + `FakeTransport` 的 **13/13** 检查覆盖排队期重复操作仅一条 `ask`、被取代后首次独立评估、快照一致性、无滞留 `requested`、刷新零新增 POST；6 次离线替身调用与账本一致，未调用真实供应商。

上述为离线替身阶段的工程记录。[前端行为与复验入口](../../../apps/web/README.md)

## P3 真实在线终验与本机交付

**2026 年 12 月 25 日，Orca 事项 #4 已关闭。** 本机试用入口为 [127.0.0.1:18742](http://127.0.0.1:18742/)，最终修复已应用 004 迁移并发布到试用环境。验收核对首页和新版 JS 均返回 200，匿名 API 返回 401。试用范围为单目标「目标词概率变化与训练损失的关系」（K1）。自然目标理解、跨领域路径与完整工作台属于正式用户形态的设计范围，首版开放范围与云端发布待评审。[首版产品方向](../../decisions/d022-mvp-general-learning.md) · [详细需求稿](../../product/mvp-prd.md) · [工作台运行指南](../../../apps/web/README.md)

**真实在线 QA 16/16 通过。** 独立 QA 在隔离浏览器、真实学习 API 与临时 PostgreSQL 运行 DeepSeek Flash，已覆盖被取代答疑后的独立评估、交卷后自动换题、先讲解再手动换题，以及防重与刷新。7 笔请求全部成功，4,777 token 与应用账本一致，按目录价复算 ¥0.00258788。证据见 Orca 事项 #4 的 e88、e90–e91，e90 附《P3 真实 DeepSeek Flash 在线终验独立 QA 报告》。可用 `orca bot item show 4` 查阅事项与附件。

**仍待核或未单独在线复现**　该批次控制台实际扣款与账户余额、409 后点击显式重试、答疑已发出真实请求时被交卷取代后的迟到拦截、供应商真实 HTTP 超时或 5xx 与重试计费。完整范围见终验报告第 8 节。脱敏验收报告可通过 Orca 查阅，截图与凭据应存于仓库外的受控位置。

## 业主试用反馈与体验建议

2026 年 12 月 25 日业主实测时，用户不懂 K1，并且发现自由目标输入与固定题域的含义冲突。三栏与工程状态分散注意力，用户看不出下一步，交卷后首屏仍像答题页。以下为产品建议与复测草案，优先级和范围待业主确认。

|学习阶段|建议的唯一主动作|可验收检查点|
|---|---|---|
|进入试用|开始这项学习|第一次打开能用自己的话说出学习主题，首屏用「目标词概率与训练损失」代替 K1。先告知本机仅支持该主题。输入一个无关目标时，用户看到明确的范围说明与可行选项，不会被无提示带进固定题。|
|正在学习|继续当前讲解或练习|桌面和手机首屏都能指出当前活动与下一步。导师、地图和运行详情按需展开，正常学习时工程状态不占主视线，等待或失败时给出用户可执行的说明。|
|进入独立检验|提交独立作答|用户能识别当前在检验自己会不会。查看提示或例子后完成的答卷显示为有帮助的练习结果。如需独立证据，使用一道未见过的新题。验收用同一正确理由比较无提示与提示后提交，核对分类和反馈。|
|已交卷或再次打开|按结果继续|首屏先展示已交卷、当前结果或评估进度及一个下一步。按导师安排显示「看讲解」或「做下一题」等一个主动作，原答作为可查看记录。刷新后仍见已交卷状态，不新增答卷或评估。确有新题时才出现对应的新作答入口。|

## P3 工作台改版工程落实 · 2026 年 12 月 25 日

本轮把[已走查的 K1 原型](../../product/prototypes/k1-workbench-prototype.html)落实到正式前端，保留学习 API、控制器、草稿/续学、独立与辅导表现区分和后端行为。首屏固定练习范围为「目标词概率与训练损失」，默认目标原话仅作学习动机记录；无关输入会明确说明开始后仍进入固定主题，不会静默切换课程。

正式页面改为单栏活动优先：做题突出题面、方向、理由和提交；提示、示例与帮助声明按需展开并明确标记本题帮助；当前题出现已确认原答后，结果替代默认答题表单，显示方向、理由保存状态、服务端结论与唯一下一步，题面和原答转为只读记录。独立表现可显式换题，辅导后表现与部分达到可显式请求复核；均复用既有 `askTutor` 和全周期防重，不新增自动请求。交卷后新输入仍在结果页下方的可展开编辑区保存。导师、地图、原答、例行受理状态和运行诊断在桌面与手机均按需展开，触屏目标为 48px。

本轮新增固定范围、提交后结果与刷新、求助后辅导结果、部分达到复核、折叠诊断和唯一换题入口回归。前端 **29/29 Vitest** 与 `tsc --noEmit --incremental false` 通过；旧测试中的 React `act(...)` 提示仍存在，不影响退出码。后端在独立 tmpfs PostgreSQL 中完成 **216/216** 全量测试，`npm run build` 与仓库外隔离构建通过，生产 bundle 为 `index-uGWijhpD.js`。最终产物在真实 Chrome、真实学习 API、独立 PostgreSQL 与 FakeTransport 下完成 **15/15** 浏览器检查：桌面独立评估与手动换题、求助后辅导结果与显式复核、390px 手机部分达到与复核、结果和新输入刷新恢复、历史记录折叠、48px 触达及零横向溢出。三份答卷与评估分类分别为 `independent`、`assisted`、`partial`；10 次替身调用与账本一致，浏览器外部请求和页面脚本错误均为 0。证据在仓库外 `/tmp/study-p3-workbench-redesign/`。独立质量验收由后续 QA 任务执行，本轮不发布、不重启或修改 18742 试用服务，不调用真实付费模型。

### 2026-12-25 提交 `76c2d3d` 推送与 Issues #2–#10 并行修复整合进度

#### 1. 基线提交与 `origin/main` 推送记录

- **提交**：`76c2d3d4753bdb5a0ce25ff7b298e446949f144b`；首行 `Add K1 learning workbench, live model runtime, and project docs`，正文两段说明为当前工作区快照原样提交、保留既有独立 QA 结论且不声明发布验收通过。共 **151 个文件**（12 个修改 + 139 个新增，`+34966/-222`），覆盖 `apps/learning` 实时模型/网关/迁移与测试、`apps/web` 工作台源码/测试/锁文件/配置、根目录 `AGENTS.md` 与 `README.md`、`archive/`（含 SHA-256 校验一致的 `phase-1-v1.0.zip`）、`content/`（含 PDF 讲义）、`docs/`（含业务研究报告 HTML、原型 HTML/PNG、工程契约与试学闭环报告、`verify.py`/`test_k1.py`）和 `tools/model-eval/README.md`。
- **推送结果**：`origin` 为公开仓库 `git@github.com:HenryLiang/study-with-ai.git`（`gh repo view` 核实 `PUBLIC`）。首次 22 端口 SSH 推送经本机代理 TUN 严重重传中断（`send-pack: unexpected disconnect`，远端引用原子保持 `ed9665e`）；改用 `gh api /meta` 官方 SHA-256 指纹核验的 `ssh.github.com:443` 通道（单次 `GIT_SSH_COMMAND`，不改远端 URL 配置）普通 `git push -u origin main` 成功：`ed9665e..76c2d3d main -> main`，上游设为 `origin/main`。无强推、无 rebase/合并、无历史改写。
- **一致性证据**：推送后 `git rev-parse HEAD`、`git rev-parse origin/main`、`git rev-parse '@{u}'`、`git ls-remote origin refs/heads/main` 均为 `76c2d3d4753bdb5a0ce25ff7b298e446949f144b`；`gh api repos/HenryLiang/study-with-ai/commits/76c2d3d4753bdb5a0ce25ff7b298e446949f144b` 返回同一 SHA，GitHub 可见。
- **敏感检查与排除项**：候选文本扫描与暂存补丁复扫仅命中测试假密钥（`sk-test-FAKE-*`、`sk-fake-*` 等），无 `.env`、日志、私钥、sqlite 或系统文件入库。未提交 `output/playwright/p3-desktop.png` 与 `p3-mobile.png`（含本地回放 `goal_id` 的临时 QA 截图，保留本地未跟踪）。
- **`git diff --check` 如实记录**：提交前未暂存跟踪修改 `git diff --check` 退出码 0；`git diff --cached --check` 报告 49 处行尾空白，全部来自新纳入文件原文（Markdown 双空格硬换行、打包 HTML 空格与一处文件末尾空行），按“提交前不修改现有内容”原样提交。当前并行修复改动的 `git diff --check` 退出码为 **0**。
- **会话模型证据**：`logs/kimi-code.log` 记录 `model=k3.2-flash modelAlias=kimi-code/k3.2-flash thinkingEffort=max`，环境变量 `KIMI_MODEL_THINKING_EFFORT=max`、`KIMI_MODEL_MAX_CONTEXT_SIZE=1048576`（1M），`config.toml` 对应模型 `max_context_size = 1048576`。本机 18742 preview 未发布新代码，早期 `16/16` 在线终验与下文“本次已实测”等旧数字均保留为当时记录，不代表本轮独立 QA 通过（本轮首轮独立 QA 未通过，汇总见 Issue #1）。

#### 2. 并行分工与主工作区整合记录

按协调者 2026-12-25 并行分工交接，主工作区按职责干净整合三路成果：

- **核心（本工作者，#2/#3/#4/#8）**：后端 `ask` 载荷可选 `intent`、Replay/Live 显式换题分支，前端 `controller.ts` 的 `askTutor`/`retry` `intent` 透传、`SubmissionResult.tsx` 的 `pending`/复核/换题主操作、测试替身 `replayBackend.ts` 的 `ask_intent` 支持、后端 `test_workbench_advance_intent.py`（6 项）与前端 `issue-regressions.test.tsx`（核心 4 项）。
- **C 路（#6/#9）**：补丁 `/tmp/study-with-ai-touch-entry.patch`（SHA-256 `c014663c0aecd9a1174520ebcdce89b46d072e195f356a4b946ad917bb407409`），仅含 `apps/web/src/styles.css`、`apps/web/src/components/GoalEntry.tsx`、`apps/web/tests/workbench-touch-entry.test.tsx`（5 项测试）。C 独立证据在 `/tmp/study-with-ai-touch-entry-c/`（其 `s6` 原样通过，基线 Vitest RED 与修复后全量证据齐备）。协调者指出的 `s9` 复验脚本 `inner_text` 超时问题（警告切换输入后卸载所致）已在 `/tmp/swa-issuefix-runtime/browser_suite.py` 修正：警告仍在显示时立即读取 `warn_text` 再切换输入，本次整合 `s9` 无超时通过。
- **B 路（#5/#7/#10）**：补丁 `/tmp/study-with-ai-feedback-a11y.patch`（SHA-256 `3fbe683373d77dac9116f07e8d7b0617c2282eafc40ef7a3eea8e0e94a866dc9`），仅含 `apps/web/src/components/ActivityPanel.tsx`、新增 `apps/web/src/feedback.css`（由 `ActivityPanel.tsx` 导入）与新增 `apps/web/tests/workbench-feedback.test.tsx`（10 项测试）。B 的完整交付报告与证据在 `/tmp/study-with-ai-feedback-a11y-evidence/delivery-report.md` 及同目录 JSON/截图（含各子项 RED/GREEN 与 B 分支 CDP 无障碍树验证）。
- **避免交叉覆盖的对齐动作**：本工作者在收到并行分工交接前已先行完成过 9 项的单机草稿修复，交接到达后按分工将其中属于其他负责人实现的草稿从共享文件恢复为 `HEAD` 基线（`ActivityPanel.tsx`、`GoalEntry.tsx`、`styles.css`、`TutorPanel.tsx`、`topic.ts`、`labels.ts`、`controller.ts`），再对 C、B 补丁逐一执行 `git apply --check`（均通过）并**原样 `git apply`**，随后仅在 `controller.ts` 重新应用纯核心 `intent` 透传。最终 `TutorPanel.tsx`、`topic.ts`、`labels.ts`、`StatusBanners.tsx`、`App.tsx`、`main.tsx` 均保持 `HEAD` 未改；三路实现无文件重叠冲突，无需额外最小交叉点改动。所有新增文件（B/C 测试与 `feedback.css` 等）均未 `git add` 或提交。

#### 3. 逐 Issue 进度、验证证据、遗留问题与下一步（整合里程碑）

**当前统一状态**：#2–#10 全部整合进主工作区并通过整合后全量与真实浏览器工程复验，**可提请协调者关闭**；GitHub Issue 实际关闭、附证据及 Orca 事项同步均由协调者执行（本工作者不评论、不关闭、不改 Issue 状态）。

|Issue（来源）|完成内容与修复要点|整合后验证证据（另附各路分支证据）|遗留问题与下一步|
|---|---|---|---|
|#2 [P1]（核心）|`SubmissionResult` 将 `pending` 纳入 `isRecheckable`，主操作“继续：做一道复核题”发送 `intent='recheck'`；说明改为回放已核对方向、理由暂缓判定故记待核（非尚未评估），不再默认只读刷新|Vitest `issue-regressions.test.tsx` #2 通过；集成后 Chrome：`已交卷 · 待核`、主按钮非“刷新评估结果”、1 次点击 `task_id` 变更且 `purpose=recheck`、`help_state=none`、`draft=''`、答卷数仍为 1、帮助曝光 0、Replay 模型调用 0。截图 `/tmp/swa-issuefix-evidence/integrated/issue-2-integrated.png`|实现无遗留；由协调者关闭 Issue，独立 QA 复验由后续安排|
|#3 [P1]（核心）|后端 `AskPayload` 可选 `intent`（`extra='forbid'`），显式 `recheck` 在 `accept_event` 跳过 `learning_help_exposures`，Replay `commit_run_step` 按 `_pick_next_entry` 新建 `recheck` 任务；前端按钮传 `'recheck'`，409/未确认重试透传 `intent`|Vitest #3、后端 `test_replay_recheck_intent_switches_to_clean_recheck_without_help_exposure`（含幂等与同键异参 409）通过；Chrome：1 次点击换题、`ask` 曝光 0、`help_state=none`、草稿空，再交卷 `help_state=none, is_first=true, novel=true`（修复前为 `ask/false/false` 且落入 `review`）。截图 `integrated/issue-3-*.png`|同上|
|#4 [P2]（核心）|Live `pending` 与 Replay 共用可推进复核主操作；Live 文案说明评估已完成、理由依据暂未充分、结论记待核（非尚未给出结论），`snap.message` 与按钮不再互指无效按钮|Vitest #4、后端 Live `pending` 子用例通过；Chrome：评估记录 `classification=pending` 存在时主按钮为复核动作，1 次点击仅 1 个事件 POST、新增模型 transport 调用 0、进入新 `recheck` 题、原答卷数不变。截图 `integrated/issue-4-*.png`|同上|
|#5 [P2]（B 路）|`ActivityPanel` 在当前题标签/题面/表单之前渲染默认可见 `<section data-testid="previous-attempt-feedback">`（显示条件：存在 `latest_attempt`、未更正、属先前任务），含 `已交卷` 与结论标签、`role="status"` 反馈原文、方向、帮助状态、引用与原答摘要；不在视口内时 `scrollIntoView` 滚入；新题确认后让位；样式在 `feedback.css`|B 分支 `workbench-feedback.test.tsx` 7 项 #5 用例（含视口内外滚动守卫）在本整合全量中通过；集成 Chrome：自动换题后 `previous_feedback_card_visible=true`、`card_above_answer_form=true`、可见反馈文本节点 1、历史折叠 `open=false`。截图 `integrated/issue-5-*-integrated.png`；B 另有从滚动底部自动滚入视口的截图与数据（`/tmp/study-with-ai-feedback-a11y-evidence/browser-all.json`）|同上|
|#6 [P2]（C 路）|`styles.css` 末尾新增 `@media (max-width: 1099px), (pointer: coarse)` 48px `min-block-size` 规则组（按钮/摘要/下拉框等）与 `@media (max-width: 640px), (pointer: coarse)` 16px `!important` 表单字号规则；`GoalEntry` 移除内联 `fontSize: 14`；桌面非触屏保持原尺寸|C 分支 5 项 `workbench-touch-entry.test.tsx` 在整合全量中全部通过（含层叠解析与 768 平板/1280 桌面断言）；集成 Chrome 390×844：5 项原失败控件全部 **48px**，全页可见控件 0 个 <48px、0 个字号 <16px、无横向溢出。截图 `integrated/issue-6-390px-integrated.png`|同上|
|#7 [P3]（B 路）|`draft-status-text` 确认态文案一行改为“原答已提交并保存（见上方原答）”（保留既有子串断言）|B 分支 #7 用例在整合全量中通过；集成 Chrome 实测 `status_text=原答已提交并保存（见上方原答）`、不含“见下方原答”。截图 `integrated/issue-7-integrated.png`|同上|
|#8 [P3]（核心）|结果页“做一道复核题”固定带 `intent='recheck'`，后端按显式意图直接由已核 `k1.CATALOG` 选未见过变式创建 `purpose='recheck'` 任务（优先换方向，无变式时 `no_unseen_variant` 保持），不经模型 `teach`/`assess` 分支改写意图；`independent`“继续：换一道 K1 题”带 `intent='advance'` 得 `followup` 巩固练习；显式意图不写帮助曝光且零模型调用|Vitest #8、后端四分类（`assisted/partial/review/pending`）零模型调用零曝光零账本增量断言通过；Chrome 桌面 `assisted`、390px `partial`、对照 `review` 均得到 `recheck`、`复核题`/`复核任务` 标签、`复核检验题` 标题且 `help_state=none`。截图 `integrated/issue-8-*-integrated.png`|同上|
|#9 [P3]（C 路）|`GoalEntry.tsx` 的 `offTopic` 正则去掉裸 `训练`，收敛为仅保留目标词、概率、损失、大模型四类关键词（去掉裸“训练”）；“训练马拉松”属离题原话仍进入固定题域但显示 `role="note"` 提示|C 分支 2 项 #9 用例在整合全量通过；集成 Chrome `s9`（当场读取警告文案无超时）：`marathon_warning_visible=true`、`marathon_warning_text` 非空，K1 相关与默认原话警告数均为 0。截图 `integrated/issue-9-marathon-integrated.png`|同上|
|#10 [P3]（B 路）|`draft-conflict` 容器加 `role="alert"`，双文本对照与处理按钮不变|B 分支 2 项 #10 用例在整合全量通过；集成 Chrome 双独立上下文真实 409：`role="alert"`、双文本完整可见；**整合环境 CDP `Accessibility.getPartialAXTree` 实测 `role='alert'`、`live='assertive'`、`atomic=true`**（`/tmp/swa-issuefix-evidence/integrated-cdp-ax.json`）。截图 `integrated/issue-10-integrated.png`|同上|

#### 4. 整合后主工作区全量验证命令与结果

- **前端类型检查与单元/组件测试**（`apps/web`）：`npm run typecheck` 退出码 0；`npm test`（Vitest）退出码 0，**4 个测试文件、48/48 通过**（`workbench.test.tsx` 29、`workbench-touch-entry.test.tsx` 5、`workbench-feedback.test.tsx` 10、`issue-regressions.test.tsx` 4）。日志 `/tmp/swa-issuefix-evidence/int-typecheck.log`、`int-vitest.log`。
- **后端全量测试**（`apps/learning`，全新独立 tmpfs PostgreSQL 18 容器 `swa-int-pg-*`、非超级用户 `study_p1_test`、随机回环端口，`TEST_DATABASE_URL=... ./.venv/bin/python -B -m unittest discover -s tests -v`）：`Ran 222 tests in 105.708s` → `OK`，退出码 0，`skipped` 计数 **0**（222/222，含原 216 项与新增 6 项）。日志 `/tmp/swa-issuefix-evidence/int-backend-full.log`。验证后该临时容器已删除。
- **正式构建**（不替换现有 `apps/web/dist`）：`npm run build -- --outDir /tmp/swa-issuefix-build/integrated/dist --emptyOutDir` 退出码 0（`tsc --noEmit` + `vite build`），产物 `assets/index-CYllOOvI.js`（309.19 kB）与 `assets/index-DLj4PMeD.css`（20.25 kB），日志 `int-build.log`。
- **真实浏览器全场景与交叉检查**（真实 Chrome 159 + 真实 FastAPI + 独立 PostgreSQL + 纯内存 FakeTransport，前端为上述 `integrated` 构建产物）：`browser_suite.py verify integrated` **9/9 `pass=True`**，`page_errors=[]`、`non_loopback_requests=[]`、`replay_model_transport_calls=0`、`live_fake_transport_calls=21 == live_ledger_attempt_rows=21`（结果 JSON `/tmp/swa-issuefix-evidence/integrated/results.json`）；`browser_extra.py integrated` **3/3 通过**（390px Replay 双击防重 1 POST/1 新题、草稿刷新恢复、跨身份 404 无泄露、Live 独立换题 `followup` 且新增模型调用 0，`integrated-extra/extra-results.json`）；CDP 无障碍树验证通过（`integrated-cdp-ax.json`）。零真实付费模型调用（FakeTransport 纯内存构造 `HttpResponse`，无任何网络 socket）。

#### 5. 约束核对与待协调者事项

- **未提交/未推送**：主工作区 `HEAD`、`origin/main`、`git ls-remote` 远端 `main` 仍为 `76c2d3d4753bdb5a0ce25ff7b298e446949f144b`；修复改动（含三路代码、测试、样式与文档）均保留在工作区未 `git commit`、未 `git push`。
- **Issue 关闭口径**：GitHub Issues #1–#10 当前均保持 `OPEN`、评论数为 `0`，未创建 PR、未评论或关闭任何 Issue。按业主与协调者规则，由协调者对已整合且复验通过的 #2–#10 执行关闭并附修复与验证证据，或由协调者决定关闭顺序（本工作者已在本里程碑报告可关闭编号：`#2, #3, #4, #5, #6, #7, #8, #9, #10`）。（**注：此条为 16:22 整合时点快照**；后续最终独立 QA 复验与 #2–#10 关闭、新 Issue #11/#12 的实际状态见下文新增专节。）
- **服务与数据保护**：`18742`/`18472`/`15472` 监听 PID 未变（`72909`/`24404`/`61197`），业主数据库容器 `swa-p3-owner-ea1951f94b40-postgres-1` 持续 `Up (healthy)` 未访问；`apps/web/dist` 三个文件 SHA-256 前后一致（仍为 `index-uGWijhpD.js` 旧产物），**本机 18742 尚未发布本次修复**。是否授权提交/推送、替换 `dist` 并发布、以及后续独立 QA 复验时间，均待协调者决策。
- **工程自验与独立 QA 边界**：以上全部为本路整合后的工程自验与整合验证，不冒充独立 QA 已通过。

### 2026-12-25 最终独立 QA 复验结论与 Issues #11/#12 修复交付记录

#### 1. 最终独立 QA 结论、Issue 实际状态与关闭顺序口径

- **最终独立 QA 报告**：`/tmp/swa-qa-final/qa-final-report.md`（QA 仅做测试与取证，未改代码/文档/服务，收尾已清理其自建进程与临时 PG 容器）。
- **最终独立 QA 验证结果（三路整合态快照）**：
  - 前端 Vitest **48/48**（`workbench.test.tsx` 29 + `issue-regressions.test.tsx` 4 + `workbench-feedback.test.tsx` 10 + `workbench-touch-entry.test.tsx` 5）；`tsc --noEmit` 与非增量 `tsc` 通过。
  - 后端全量 unittest **222/222**（`Ran 222 tests`，退出码 0，`skipped=0`），跑在独立 tmpfs PostgreSQL 18 容器与非超级用户 `study_p1_test` 上。
  - 正式构建产物 **`assets/index-CYllOOvI.js`（309.19 kB）与 `assets/index-DLj4PMeD.css`（20.25 kB）**，与第 4 节整合工程自验产物文件名/大小完全一致（同源确定性证明）。
  - 真实 Google Chrome `159.0.8154.113` + 真实学习 API（`create_app` + `uvicorn` + `worker.run_once`）+ 独立 PostgreSQL + 纯内存 FakeTransport：**Issues #2、#3、#4、#6、#7、#8、#9、#10 原复现路径与验收标准全部通过；#5 按 Issue 原文限定的“Live 导师评估后自动安排后续题的默认首屏”路径全部通过**。`ask` 可选 `intent` 向后兼容（缺省普通提问仍计帮助并影响 `assisted` 分类，显式 `advance/recheck` 0 曝光 0 模型调用、分类与标签正确），OpenAPI 与 `HEAD` 深度相等。全局 `non_loopback=0`、`pageerror=0`、零真实付费模型调用。
- **GitHub Issue 实际状态（已用 `gh issue list` 核对）**：原始 **#2–#10 已全部在 GitHub 关闭（`CLOSED`，`closedAt` 为 `2026-12-25T14:24:58Z`–`14:25:41Z`）**；`#1`（工作台分阶段改版独立验收缺陷汇总/发布决策单）保持 `OPEN`；最终 QA 新发现的 **#11、#12 保持 `OPEN`**。（**注：此为第一轮编码自验时点快照**；后续 #12 与 #11（含 QA-R1）均已先后通过独立 QA 复验并由协调者关闭，最新状态为 **#2–#12 全部 `CLOSED`、仅 `#1` `OPEN`**，见下文「#11 最终独立 QA 复验通过与收尾状态」专节。）
- **#11、#12 的来源（新发现，非 #2–#10 回归未过）**：最终 QA 在确认 #2–#10 通过的同时新发现两个 P3 并单独建单：**F-1 → Issue #11**（“上一题结果与反馈”卡正文在手动换题后变成换题通知、在新题后续答疑后变成新答疑回复）、**F-2 → Issue #12**（普通答疑后 `help_state='ask'` 在界面显示原始英文 `ask`）。F-2 为 `HEAD` 基线既有轻微文案问题；F-1 为整合时采用直接绑定 `snap.message` 方案带来的同卡片边界缺陷（不影响 #5 原首屏验收）。
- **关闭顺序修正**：正确顺序统一为 **“先独立 QA 复验通过，再由协调者关闭 Issue 并附修复与验证证据”**。原始 #2–#10 已按此顺序完成（先 QA 复验通过、后关闭）；#11/#12 亦按此顺序推进——编码方已完成修复与工程自验，**下一步先由独立 QA 快速复验，复验通过后再由协调者关闭**。根 `README.md` 早期“先统一关闭、随后安排独立 QA”的字面顺序措辞已修正。本机 `18742` 仍伺服旧版 `index-uGWijhpD.js`（`apps/web/dist` 未替换），`#1` 与是否发布由业主/协调者决定。

#### 2. Issue #11 逐项记录（上一题反馈卡正文归属）

- **根因**：`apps/web/src/components/ActivityPanel.tsx` 的上一题反馈卡仅在 `previousAttempt`（`snap.latest_attempt` 属于先前任务且未更正）存在时显示卡片标题、结论标签、方向、帮助记录和原答，但正文 `<p data-testid="previous-attempt-message">` 直接读取实时 `snap.message`（即服务端 `goal.message`）。后端在手动换题（`ask` + `intent='advance'/'recheck'`）提交 commit 时把 `goal.message` 写为换题通知（`已为你换了一道复核题…` / `已为你换了一道新的练习…`），后续普通 `ask`（`teach`）或 `help` 又会把 `goal.message` 改写为新题答疑回复或帮助文本，导致卡片正文被不属于上一题的文本覆盖。
- **完成内容与最小修复**（不改后端、不改 API 契约、不改卡片显示条件/样式/滚动逻辑）：
  - `apps/web/src/controller.ts`：`WorkbenchState` 新增 `attemptFeedbackById: Record<string, string>`，在 `applySnapshot`（已经 `snapshotSeq`/`revision` 单调过滤）中维护：
    - 当 `latest_attempt` 属于当前题且未更正、`progress.basis` 已含该 `attempt_id`（已评估）、无 `retryable_run`、无在途运行（`pending_runs` 无 `received/running`）且 `message` 非过渡/状态提示（非“回答已保存/问题已记录/换题请求已记录/已暂停/已恢复学习/已受理重试”等前缀）时，记录 `attemptFeedbackById[attempt_id] = snap.message`。因此在同题结果页期间锁定的是上一题的真实反馈，手动换题 202 受理后的过渡提示不会污染它。
    - 对自动换题原子提交（首份可见快照 `current_task` 已是新题而 `message` 仍是自动换题反馈）的情况：若 `latest_attempt` 属于先前任务且该 `attempt_id` 尚未锁定，仅当 `snap.message` 匹配自动换题反馈特征（`isAutoSwitchFeedbackMessage`：`上一题…` 或 `（回放评分替身…` 前缀且非过渡消息）时**只锁一次**，后续新题消息不再覆盖。
    - `openGoal`、`leaveGoal`、`executeCreateGoal`、`clearToken` 以及 `setToken` 发生 token 变更时清空 `attemptFeedbackById`，杜绝跨目标/跨身份串数据。
  - 导出纯函数 `previousAttemptFeedbackText(snap, attemptId, progressState, feedbackByAttempt)`：优先返回 `feedbackByAttempt[attemptId]` 非空锁定值；无锁定值时若 `snap.message` 为 `isAutoSwitchFeedbackMessage` 则沿用（保持自动换题刷新后仍见 `INDEP_MESSAGE` 等原反馈）；否则回退为按 `previousProgress.state` 派生的上一题结论说明（如 `上一题结果记为部分达到，方向或理由还未完整达到要求；原答与结论以服务端记录为准。`），绝不把换题通知或新答疑回复放进上一题卡正文。
  - `apps/web/src/components/ActivityPanel.tsx`：`previous-attempt-message` 改为渲染 `previousFeedbackText`（调用上述函数）；卡片其余标签、`previous-attempt-state`、`previous-attempt-answer`、方向、帮助记录、引用、DOM 位置、`role="status"` 与 `scrollIntoView` 逻辑完全不变。
- **回归测试**：
  - 新增 `apps/web/tests/issue-11-12-regressions.test.tsx` 中 #11 共 **4 项**：① 路径 A `partial` 手动 `recheck` 卡片正文锁定上一题导师反馈、不变成换题通知，标签 `部分达到`/原答/新题空输入/新题 `helps=0` 保持；② 路径 A 对照 `independent` 手动 `advance`（`followup`）卡片正文锁定上一题讲解反馈；③ 自动 `independent` 换题首屏 `INDEP_MESSAGE` 正确后，新题普通 `ask`（载荷键仅 `['text']`）与 `help` 更新 `snap.message` 均不改写卡片正文，导师区仍显示新回复；④ 路径 A+B 串联及刷新无内存快照兜底（手动换题通知与新答疑均不被当作上一题正文展示）。
  - 既有 `workbench-feedback.test.tsx` 7 项 #5 用例（含自动换题刷新后仍见 `INDEP_MESSAGE`、视口内外滚动守卫、新题确认后让位等）与 `workbench.test.tsx` 29 项全部原样保留并通过。
- **验证证据**：Vitest 该文件修复前 **4/4 #11 用例 RED**（精确失败于换题通知/新答疑文本）；修复后与全量 **55/55** 通过。真实 Chrome 159 路径 A、路径 B、自动换题首屏保持与刷新兜底全部通过（明细见第 4 节与 `apps/web/README.md` 对应小节）。
- **遗留问题与下一步**：无已知实现遗留；无内存快照且 `goal.message` 已被新题消息覆盖的极端刷新场景按 Issue #11 允许的备选方案回退为服务端分类结论说明（正文仍非换题通知或新答疑）。当前 #11 在 GitHub 为 `OPEN`；**下一步由独立 QA 快速复验通过后，再由协调者关闭并附证据**。（后续已闭环：独立 QA 首轮复验发现 QA-R1 前缀兜底残留，经编码方收窄修复后已通过最终独立 QA 复验并由协调者关闭，#11 现为 `CLOSED`。）

#### 3. Issue #12 逐项记录（普通答疑帮助状态中文标签）

- **根因**：`apps/web/src/labels.ts` 的 `helpStateLabel(state)` 覆盖 `none/hint/example/review/mixed/external/unknown`，缺少 `case 'ask'`，落入 `default` 原样返回枚举字符串 `'ask'`。后端 `k1.compute_help_state` 在普通答疑（`kind='ask'` 且已交付）为本题唯一帮助类型时返回 `'ask'`；声明区、结果页 `帮助记录`、导师面板“当前活动性质”、上一题卡与学习记录中的帮助标签都调用 `helpStateLabel`，因此全部显示英文 `ask`。
- **完成内容与最小修复**：`apps/web/src/labels.ts` 的 `helpStateLabel` 增加 `case 'ask': return '已记录答疑帮助';`（仅 2 行代码改动）。该单一入口同时修正全部五处展示位置；帮助记录列表的类型标签仍由 `helpKindLabel('ask')` 显示为 `答疑`（不变）；`none/hint/example/review/mixed/external/unknown` 与未知状态回退原样不动；后端 `compute_help_state`、独立/辅导分类规则与显式 `intent` 语义均未触碰。
- **回归测试**：`issue-11-12-regressions.test.tsx` 中 #12 共 **3 项**：① `helpStateLabel` 对 `ask` 返回 `已记录答疑帮助` 且其余所有标签与未知回退逐值断言不变；② 普通 `ask`（断言请求 `payload` 键精确为 `['text']`）后帮助声明与导师面板显示中文标签、`activity-help` 显示 `答疑`，再提交后结果页显示 `帮助记录：已记录答疑帮助`、分类为 `已交卷 · 辅导后表现`，`attempt.help_state` 仍为 `'ask'`；③ 普通答疑后显式 `recheck`：新题 `helps` 为空、`help_state='none'` 显示 `本题暂无已记录帮助`，上一题卡帮助记录显示上一题自身的 `已记录答疑帮助`、标签 `辅导后表现` 且正文保持上一题反馈（同时交叉验证 #11）。
- **验证证据**：Vitest #12 三项修复前 RED（`expected 'ask' to be '已记录答疑帮助'` 等）修复后 GREEN；真实 Chrome 实测普通 `ask` 后声明区显示 `服务端记录的本题帮助状态：已记录答疑帮助`、SQL 确认 1 条 `kind='ask', delivery_status='delivered'` 曝光、随后提交 DB 分类 `assisted`、结果页 `帮助记录：已记录答疑帮助`；390px 触屏实测 `external` 仍显示 `已声明外部帮助`、显式复核新题仍 `本题暂无已记录帮助`。
- **遗留问题与下一步**：无已知实现遗留，未改变任何分类或显式换题/复核语义。当前 #12 在 GitHub 为 `OPEN`；**下一步由独立 QA 快速复验通过后，再由协调者关闭并附证据**。（**后续已闭环**：独立 QA 快速复验确认 #12 全部通过，协调者已在 GitHub 关闭 #12，当前为 **`CLOSED`**。）

#### 4. #11/#12 修复后全量验证命令、构建产物与真实 Chrome 结果（工程自验）

- **前端（工作目录 `apps/web`）**：
  - `npm run typecheck` 退出码 **0**；`npx tsc --noEmit --incremental false` 退出码 **0**（`/tmp/swa-fix-11-12/logs/frontend-typecheck.log`）。
  - `npm test`（`vitest run`）退出码 **0**：**5 个测试文件、55/55 通过**（`workbench.test.tsx` 29 + `workbench-feedback.test.tsx` 10 + `workbench-touch-entry.test.tsx` 5 + `issue-regressions.test.tsx` 4 + `issue-11-12-regressions.test.tsx` 7）。日志 `/tmp/swa-fix-11-12/logs/vitest-all.log`；修复前新增测试 RED 日志 `/tmp/swa-fix-11-12/logs/red-issue-11-12.log`（7/7 失败且均为目标产品断言）。历史 Vitest `act(...)` stderr 提示与基线一致，非失败。
  - 正式构建（不替换 `apps/web/dist`）：`npm run build -- --outDir /tmp/swa-fix-11-12/build/formal --emptyOutDir` 退出码 **0**，产物：
    - `assets/index-BH5mMXEz.js`（311.05 kB，311,058 B），SHA-256 `e87f5d8bf62ee9ac9b2c854e31c512bd464ee2570c590e6213bfeee69aaab9ee`；
    - `assets/index-DLj4PMeD.css`（20.25 kB，20,256 B，与整合态 CSS 同名同哈希，因未改样式），SHA-256 `2e279d4b25569ce5423716a2fabc76f49fab6abfa39346d9579f7cd93abc553b`。
    - 日志 `/tmp/swa-fix-11-12/logs/build-formal.log`。上文整合态与最终独立 QA 基线证据为 **`index-CYllOOvI.js` / `index-DLj4PMeD.css`（48/48、222/222）**，两者口径分别标注、互不混淆。
- **后端**：本轮未改 `apps/learning/` 任何生产代码、迁移或测试（`apps/learning` 的现有未提交差异仍属上一里程碑 #2/#3/#4/#8 整合内容）。按“若改后端则补全量后端测试”规则未重跑后端全量；最终独立 QA 对同一后端代码实测的 **222/222** 结论与 OpenAPI 一致性继续有效。
- **真实 Chrome 159 + 学习 API + 独立 PostgreSQL + FakeTransport**（脚本与全部原始证据在 `/tmp/swa-fix-11-12/e2e/` 与 `/tmp/swa-fix-11-12/shots/`）：
  - 自建独立 tmpfs PostgreSQL 18 容器（`study_p1_test` 非超级用户 `rolsuper=f/rolcreatedb=f/rolbypassrls=f`，绑定随机回环端口），`migrate.run_migrations` 建全新测试库；`create_app` + `uvicorn` 提供 API，`learning.worker.run_once` 真实处理任务并传入纯内存 `FakeTransport`；后端进程内 socket 守卫阻断非回环 `connect`/`connect_ex`，清除真实 API key 与代理变量、使用假密钥。前端用 `vite preview --outDir /tmp/...` 伺服（未碰 `dist`）。真实 Chrome `channel="chrome"`（实测版本 `159.0.8154.113`）带指向 `127.0.0.1:9` 的代理参数与 `context.route` 回环白名单。
  - **RED（对整合前构建 `index-CYllOOvI.js` 跑同一套件）**：4 个业务场景全部失败，精确复现 #11 路径 A（`已为你换了一道复核题…` 冒充上一题正文）、#11 路径 B（新答疑回复覆盖卡片正文）、#12（`ask` 未翻译为中文）；全局安全核验 3/3 通过。结果 `e2e/results-prefix-red.json`。
  - **GREEN（对修复后构建 `index-BH5mMXEz.js` 在全新干净数据库重跑同一套件）**：**4/4 业务场景 + 3/3 安全核验全部通过，套件退出码 0**（结果 `e2e/results-fixed-green.json`）：
    - 路径 A：手动 `recheck` 后卡片正文精确等于上一题导师反馈，`tutor-message` 为换题通知；卡片 `top=15.66, bottom=172.55 < 900`，不在 `<details>` 内、在题面前，`部分达到` 与原答保持，换题 transport 增量 0、曝光增量 0、答卷数仍为 1、分类仍为 `['partial']`。
    - 路径 B（手动换题后普通 `ask`）：`tutor-message` 为新答疑回复而卡片正文仍为 `PRIOR_B`；声明区/导师面板/`activity-help` 中文标签正确；SQL `ask/delivered` 曝光 1 条；随后提交 `help_state='ask'`、DB 分类序列 `['partial', 'assisted']`，结果页 `帮助记录：已记录答疑帮助`。
    - 自动换题保持与自动换题后路径 B：首屏 `INDEP_MESSAGE`、`top=15.66, bottom=217.55`、卡片在题面前、标签 `独立表现`、原答保留、输入空；普通 `ask` 后卡片正文不变；整页 `reload()`（服务端 `message` 已是新答疑）后卡片正文回退为 `上一题方向与理由核对通过，本次记为独立表现；原答与结论以服务端记录为准。`（不含新答疑），标签与原答保持。
    - 390×844 触屏相邻行为：普通 `ask` 标签中文；`external` 仍 `已声明外部帮助`；显式复核新题 `none`/`本题暂无已记录帮助`、曝光与模型调用增量 0；上一题卡正文与帮助标签保持上一题归属；横向溢出 `0px`，帮助声明 summary `48px`。
    - 安全终核：所有浏览器上下文合计 **`non_loopback=0`、`pageerror=0`**；`llm_attempts` **17** 行（`succeeded=17`，`SUM(total_tokens)=2040=120×17`）与 `FakeTransport` **17** 次调用完全一致，`socket_guard_blocks=[]`（零真实付费模型、零非回环请求）。

#### 5. 模型证据、Git 与服务保护终检及下一步交接

- **实际会话模型证据**（编码方 Session `session_e1d93836-9c94-48cb-a0d1-3ea255004299`）：进程链 `kimi-code`（PID 73103），环境 `KIMI_MODEL_THINKING_EFFORT=max`、`KIMI_MODEL_MAX_CONTEXT_SIZE=1048576`（1M）；`~/.kimi-code/sessions/wd_study-with-ai_74294ca5d9fb/session_e1d93836-9c94-48cb-a0d1-3ea255004299/logs/kimi-code.log` 全程唯一 `llm config` 为 `2026-12-25T14:30:27.835Z INFO llm config turnStep=0.1 provider=openai model=k3.2-flash modelAlias=kimi-code/k3.2-flash thinkingEffort=max systemPromptChars=29991 toolCount=27`（无其他 `llm config` 改档行；截至归档 `llm request`/`llm response` 各 49）；`agents/main/wire.jsonl` 的 `usage.record` 模型集合为 `["kimi-code/k3.2-flash"]`；`~/.kimi-code/config.toml` 对应模型 `max_context_size = 1048576`。归档 `/tmp/swa-fix-11-12/model-evidence.json`。结论：全程为 **Kimi K3.2 Flash（`kimi-code/k3.2-flash`）、思考强度 `max`、1M 上下文**，未委派子代理或改派其他模型。
- **未提交/未推送/未操作 GitHub Issue**：`HEAD`、`origin/main` 保持 `76c2d3d4753bdb5a0ce25ff7b298e446949f144b`；未 `git commit`、未 `git push`、未创建 PR、未评论/编辑/关闭任何 Issue；`git diff --check` 退出码 **0**。GitHub 当前状态（历史时点）：`#2–#10` `CLOSED`（协调者关闭），`#1` `OPEN`，`#11`/`#12` `OPEN`。（**收尾核对更新**：现 `#11`、`#12` 均已 `CLOSED`，`#2–#12` 全部关闭，仅 `#1` `OPEN`。）
- **受保护服务与 `dist`**：`18742`/`18472`/`15472` 监听 PID 仍为 `72909`/`24404`/`61197`（启动时间未变），业主容器 `swa-p3-owner-ea1951f94b40-postgres-1` 持续 `Up (healthy)` 未访问；`apps/web/dist` 三文件 SHA-256 前后完全一致（`index.html` `770204b9…`、`index-uGWijhpD.js` `3fe120eb…`、`index-C9pNvlvc.css` `3de10abd…`）。`18742` 仍伺服旧版，**本机未发布 #11/#12 修复**。编码方自建的全部 `vite preview`/后端进程已停止、临时 PG 容器 `swa-fix11-12-pg-0d4d6b` 已 `docker rm -f` 删除。
- **下一步（给独立 QA 与协调者）**：
  1. **独立 QA 快速复验 #11、#12**（建议直接基于当前工作区源码构建至 `/tmp` 新目录，或在干净环境复跑 `/tmp/swa-fix-11-12/e2e/` 脚本——先运行 `stack_ctl.py start <tag> <build_dir>` 拉起独立 PG 与栈，再运行 `browser_suite.py`；该脚本要求测试后端 `/stats` 与 `worker` 无锁冲突，已在本次两轮完整运行验证）。重点复核：#11 路径 A 手动换题、#11 路径 B 新题普通 `ask` 后卡片正文与 `tutor-message` 的归属分离、自动换题首屏与原答/分类保持、#12 普通答疑中文标签与 `assisted` 分类不变、显式 `intent` 新题 `none` 帮助状态与零模型调用，以及非回环/`pageerror`/账本对账为 0 或一致。
  2. **独立 QA 复验通过后**，由协调者在 GitHub 关闭 **#11、#12** 并附修复与验证证据（同步 Orca 事项）。若独立 QA 发现问题，退回本地 Kimi Code 修复补测。
  3. 是否提交/推送、替换 `apps/web/dist` 并发布到 `18742`、以及如何处理 `#1` 发布汇总单，均待协调者与业主另行决策；本次任务未执行任何发布动作。

### 2026-12-25 独立 QA 复验后 #12 关闭与 #11 QA-R1 残留边界修复（编码方：本地 Kimi Code）

#### 1. 独立 QA 复验结论与 GitHub 实际状态（本轮只读核对）

- **独立 QA 快速复验报告**：`/tmp/swa-qa-reverify-11-12/qa-reverify-report.md`（重点见 §4.4）。该轮独立 QA 确认：
  - **#12 全部通过**：普通 `ask` 后声明区、结果页、导师面板、上一题卡、`learning-records` 五处均显示 `已记录答疑帮助`；SQL 新增 1 条 `ask`/`ask`/`delivered` 曝光；再交卷 `help_state='ask'`、DB 分类 `assisted`；显式 `advance`/`recheck` 0 新增曝光、0 模型调用；`none`/`hint`/`external` 等标签与 390px 表现正确。**#12 已由协调者在 GitHub 关闭，本轮 `gh issue view 12 --json number,state` 实测为 `CLOSED`**。
  - **#11 主路径通过但存在 QA-R1**：原 Issue 两条复现路径（A 手动换题、B 手动/自动换题后普通 `ask`）及 #5 自动换题首屏、原答、分类、滚入视口均通过；但新发现 P3 残留边界 **QA-R1**：手动换题并整页刷新后，在新题普通 `ask` 若导师回复以“上一题”开头（如学习者问“这题跟上一题有什么区别？”），该新答疑被写入 `attemptFeedbackById[上一题 attempt_id]` 并显示为上一题卡正文。QA 已在真实 Chrome + Live API + 独立 PG + FakeTransport 与 Vitest 探针两套证据中稳定复现（`results-green4.json` `edge_manual_switch_reload_then_ask_prefix_prev` 的 `reproduced_new_ask_locked_as_prev_feedback: true`）。
- **本轮 `gh issue view 11` 只读核对**（QA-R1 编码自验时点快照）：**#11 仍为 `OPEN`**。按任务规则，编码方**未提交、未推送、未创建 PR、未评论或编辑或关闭任何 Issue**，也未修改/重启业主服务或替换 `apps/web/dist`。（后续结果：#11 已通过最终独立 QA 快速复验并由协调者关闭为 `CLOSED`，见下一节。）

#### 2. QA-R1 根因与收窄修复（仅改前端，后端零改动）

- **根因**：
  1. `apps/web/src/controller.ts` 的 `applySnapshot`（约 726–731 行）在 `latest_attempt` 属于先前任务（`!belongsToCurrentTask`）且 `attemptFeedbackById` 无该 `attempt_id` 时，只检查 `isAutoSwitchFeedbackMessage(snap.message)`，不要求本会话内确实观察到“上一快照 `current_task` 是该 attempt 所属任务 → 当前已切到新任务”的切换跃迁。手动换题并整页刷新后 `attemptFeedbackById` 清空，给了后续快照补锁机会。
  2. `isAutoSwitchFeedbackMessage`（原 152–156 行）仅用裸前缀 `trimmed.startsWith('上一题') || trimmed.startsWith('（回放评分替身')` 判断自动换题反馈。而 `previousAttemptFeedbackText` 在内存无锁定快照时也会调用 `isAutoSwitchFeedbackMessage(snap.message)` 直接回显 `snap.message`。因此只改 `applySnapshot` 不足以阻断：新题普通 `ask` 以“上一题”开头的答疑回复仍会经 `else if` 锁入或直接经 `previousAttemptFeedbackText` 回显到卡片正文。
- **修复内容**（`apps/web/src/controller.ts`）：
  - `isAutoSwitchFeedbackMessage` 收窄为两类真实提交换题反馈特征（均排除过渡/空消息）：
    - `LIVE_AUTO_SWITCH_FEEDBACK_MESSAGES`：后端 `live_runtime.py:757-766` `_safe_submit_message` 的 **5 句完整精确文案**（覆盖 `independent`/`assisted`/`partial`/`pending`/`review`；经全仓检索该函数仅在提交 `assess` 自动换题的 `plan_submit` 原子提交中写入 `goal.message`，不会被手动换题、普通 `ask`、`help` 或过渡状态写入）。
    - 回放提交反馈精确前缀 `REPLAY_SUBMIT_FEEDBACK_PREFIX = '（回放评分替身，非真实模型评分，不授予掌握）程序核对'`（对应 `k1.submit_feedback_message`；回放模式无 LLM，回放 `ask` 为 `（回放说明）…`、手动换题为 `（回放）已安排…`，均不可能命中）。
  - `applySnapshot` 非当前题补锁分支新增会话内切换跃迁条件：新增私有字段 `previousTaskForFeedback: { goalId, id, version } | null`，在每次 `applySnapshot` 末尾更新为当前快照的 `current_task`，并在 `beginEpoch()` 中统一重置为 `null`（覆盖 `openGoal`、`leaveGoal`、`clearToken`、`setToken`、`executeCreateGoal` 等全部 epoch 切换入口，与 `attemptFeedbackById` 清空生命周期对齐）。仅当 `prevTask` 非空、其 `goalId/id/version` 与 `latestAttempt` 的所属任务完全一致、该 `attempt_id` 尚未锁定且 `snap.message` 通过收窄后的 `isAutoSwitchFeedbackMessage` 时，才写入 `attemptFeedbackById[attempt_id]` 一次。整页刷新/初始加载首份快照 `prevTask` 为 `null`，绝不补锁。
  - `previousAttemptFeedbackText` 取值顺序保持为：① `feedbackByAttempt[attemptId]` 非空锁定快照；② `isAutoSwitchFeedbackMessage(snap.message)` 为真时的 `snap.message`（即自动换题后服务端 `message` 尚未被新题消息覆盖的精确反馈原文，保留 `workbench-feedback.test.tsx` 自动换题后立即刷新仍见 `INDEP_MESSAGE` 的既有行为）；③ `previousAttemptFallbackExplanation(progressState)`（按 `independent/assisted/partial/review/pending` 派生并明确写明“原答与结论以服务端记录为准”的安全说明，不冒充导师原文）。
  - **保留的既有行为**：不刷新场景下 `belongsToCurrentTask` 阶段的反馈锁定（手动换题后卡片继续展示上一题导师反馈原文）；自动换题首屏 `previous-attempt-feedback` 默认可见与 `scrollIntoView` 视口守卫、刷新可见及新题确认后让位；`previous-attempt-state` 分类标签、`previous-attempt-answer` 原答、方向、帮助记录（含 #12 的 `已记录答疑帮助`）；`ask` 可选 `intent` 与显式 `advance`/`recheck` 的后端契约（0 模型调用、0 帮助曝光、`help_state='none'`）；`ActivityPanel.tsx`、`labels.ts`、`replayBackend.ts` 本轮零改动。

#### 3. 回归测试 RED→GREEN 与静态检查、构建

- **回归用例**：`apps/web/tests/issue-11-12-regressions.test.tsx` 新增 `Issue #11 QA-R1 反馈锁定收窄回归` **5 项**（文件总用例 7 → **12**，全量 55 → **60**）：
  1. QA-R1 精确复现（`partial` 交卷 → 手动 `recheck` → 卸载重挂载模拟整页刷新 → 新题普通 `ask` “这题跟上一题有什么区别？” 回复 `上一题讲的是目标词概率与负对数的关系，本题换了初始概率，区别在于基数不同。`）：断言 ask 载荷键仅 `['text']`、刷新后与 ask 后卡片正文均精确等于 `PARTIAL_FALLBACK`、不等于/不包含新答疑、`tutor-message` 显示新答疑、标签 `部分达到` 与原答保持。
  2. 不刷新对照：手动换题不刷新时锁定反馈不被新题“上一题”前缀 `ask` 或随后 `help` 改写。
  3. 新题帮助与过渡消息边界：手动换题刷新后通过包装 `fetch` 改写快照 `message` 为“上一题”开头的帮助/回顾文案、手动换题通知、过渡文案或回放换题通知，卡片正文始终保持 `PARTIAL_FALLBACK`。
  4. 自动换题首屏与刷新边界：首屏 `INDEP_MESSAGE`、自动换题后未刷新普通 `ask`（“上一题”开头）不改写、未穿插消息即刷新仍 `INDEP_MESSAGE`、刷新后再 ask 及不刷新锁定后刷新均回 `INDEP_FALLBACK`。
  5. `previousAttemptFeedbackText` 纯函数白名单：无锁定时拒绝普通“上一题”前缀答疑/帮助与手动换题通知、接受精确 `PARTIAL_AUTO_MESSAGE`、有锁定时锁定值优先。
- **Vitest RED（未改生产代码时运行）**：`npx vitest run tests/issue-11-12-regressions.test.tsx` → **12 项中 4 失败、8 通过**（`logs/vitest-issue11-red.log`）。失败的 4 项全部失败在目标产品断言（卡片正文 `Received` 分别为新答疑 `上一题讲的是…` 或帮助文案 `上一题相关的提示…`，而非 `PARTIAL_FALLBACK` / `INDEP_FALLBACK`），非渲染/语法崩溃；不刷新对照与原有 7 项均通过。
- **GREEN 与独立探针**：
  - `npm run typecheck` 退出码 **0**，`npx tsc --noEmit --incremental false` 退出码 **0**。
  - `npm test`（`vitest run`）退出码 **0**：**5 文件 60/60 通过**（`workbench.test.tsx` 29 + `issue-regressions.test.tsx` 4 + `workbench-touch-entry.test.tsx` 5 + `workbench-feedback.test.tsx` 10 + `issue-11-12-regressions.test.tsx` 12）。原 4 个测试文件未修改（QA 报告 §2 已核对原 48 项逐字节未变）。日志 `/tmp/swa-qa-r1-fix-11/logs/vitest-all-1.log`。
  - 将独立 QA 的探针文件 `/tmp/swa-qa-reverify-11-12/qa-boundary-probe.test.tsx` 临时复制进 `tests/` 运行后**立即删除**（已核实仓库无残留）：**P1（不刷新）与 P2（QA-R1）2/2 通过**，`P2_CARD_BODY_AFTER_ASK_STARTING_上一题` 为 `上一题结果记为部分达到，方向或理由还未完整达到要求；原答与结论以服务端记录为准。`（日志 `logs/vitest-qa-probe.log`）。
- **正式构建（输出到 `/tmp`，不替换 `apps/web/dist`）**：`npm run build -- --outDir /tmp/swa-qa-r1-fix-11/build/formal --emptyOutDir` 退出码 **0**，产物 `assets/index-ox7HoIwc.js`（311.89 kB，311,895 B，SHA-256 `f9fe2c1a6f958c275680f29e762d36bf961131ebe80759b56f318e4566b5fc64`）与 `assets/index-DLj4PMeD.css`（20,256 B，SHA-256 `2e279d4b25569ce5423716a2fabc76f49fab6abfa39346d9579f7cd93abc553b`）。`apps/web/dist` 三文件 SHA-256 前后完全一致（仍为 `index-uGWijhpD.js` / `index-C9pNvlvc.css`）。
- **后端是否改动**：本轮未改后端任何文件；43 个 `apps/learning` 下 `.py`/`.sql`/`.toml` 文件 SHA-256 前后核对 **43/43 全部一致**。按任务“若改后端则补全量后端测试”规则无需重跑后端全量，继续引用独立 QA 对同一后端哈希实测的 **222/222**（`/tmp/swa-qa-final/logs/backend-full.log` 及本轮独立 QA 报告 §2 核验）结论；浏览器复验实际运行了该后端的真实 Live API、迁移与 worker 路径。

#### 4. 真实 Chrome + Live 学习 API + 独立 PostgreSQL + FakeTransport 定向复验（编码方自验）

- **栈与三层外连防护**：自建 tmpfs `postgres:18-alpine` 容器 `swa-qa-r1fix-pg-c1a84a`（绑定随机回环端口 `127.0.0.1:53580` 而非业主 `15472`，只读挂载 `001-p1-init.sql`，角色 `study_p1_test` 实测 `rolsuper|rolcreatedb|rolbypassrls = f|f|f`）。每轮测试使用 `DROP/CREATE` 全新创建并经 `migrate.run_migrations` 迁移的数据库。后端 `e2e/e2e_backend.py` 以 `create_app` 启动真实 uvicorn API（随机回环端口），后台线程调用真实 `worker.run_once(dsn, transport=FakeTransport, env=...)`；`FakeTransport` 纯内存返回 `HttpResponse`（固定 `total_tokens=120`），进程内包装 `socket.connect`/`connect_ex` 拦截一切非回环地址并清零计数，启动时清除真实 `*_API_KEY` 与代理环境变量、仅注入假密钥。前端用 `vite preview --outDir <build_dir>`（带 `SWA_API_PROXY_TARGET` 仅指向自建 API）伺服。真实 Chrome（Playwright `channel="chrome"`，版本 `159.0.8154.113`，headless）带 `--proxy-server=http://127.0.0.1:9 --proxy-bypass-list=127.0.0.1;localhost` 死代理参数，且 `context.route` 拦截并记录一切非回环请求。
- **同一脚本 RED→GREEN**：`e2e/qa_r1_browser.py` 在 RED 与 GREEN 两次运行之间未改动，SHA-256 均为 `0ec03aac5e8e377764f14f40f7d644ae19dd3758ce2083cc29156b214dbaf643`。
  - **RED**（`results-red_ev.json` / `logs/chrome-red_ev.log`，退出码 0 因 `EXPECT_PASS=0`）：
    - 被测构建：在 `/tmp/swa-qa-r1-fix-11/prefix-web` 独立副本中仅反向还原 `controller.ts` 本轮 4 处改动后构建的 `index-BH5mMXEz.js`，SHA-256 实测为 **`e87f5d8bf62ee9ac9b2c854e31c512bd464ee2570c590e6213bfeee69aaab9ee`**，与独立 QA 复现 QA-R1 时使用的修复前构建**逐字节一致**。全新数据库 `swa_qar1_red_ev_test`。
    - 结果：**2 通过、2 失败（`scenarios_all_pass: false`），`safety_all_pass: true`**：
      - `qa_r1_manual_switch_reload_ask_prefix_prev` **失败于 QA-R1 目标断言**：刷新后 ask 前卡片正文为安全说明 `PARTIAL_FALLBACK`，但普通 ask 后卡片正文变为新答疑 `上一题讲的是目标词概率与负对数的关系…`（`reproduced_new_ask_locked_as_prev_feedback: true`），`tutor-message` 同为该新答疑；标签与原答仍正确。
      - `auto_switch_first_screen_and_reload_boundaries` 失败于收窄后预期（旧版在整页刷新初始加载时无切换跃迁也把 `INDEP_MESSAGE` 锁入内存，导致随后 ask 后仍显示 `INDEP_MESSAGE` 而非回退到 `INDEP_FALLBACK`）。
      - `control_manual_switch_no_reload_ask_and_help_prefix`（不刷新对照）与 `explicit_advance_intent_and_non_prefix_reply`（显式 `advance` 与非前缀回复）在修复前通过，符合预期。
    - RED 截图 `shots/red_ev_s1_card_after_reload_ask.png` 已目视核对：卡片标题 `上一题结果与反馈`、标签 `部分达到`，正文确实是被错误锁定的新答疑原文。
  - **GREEN**（`results-green_ev.json` / `logs/chrome-green_ev.log`，**退出码 0**）：
    - 被测构建：本轮正式构建 **`index-ox7HoIwc.js`**（SHA-256 `f9fe2c1a…`）。全新数据库 `swa_qar1_green_ev_test`。
    - 结果：**4/4 场景全部通过、`scenarios_all_pass: true`、`safety_all_pass: true`、`all_pass: true`**：
      1. `qa_r1_manual_switch_reload_ask_prefix_prev`：手动 `recheck`（`intent='recheck'`）后卡片为 `PRIOR_A`，手动换题模型调用增量 0、帮助曝光增量 0；`page.reload()` 后卡片正文精确为 `PARTIAL_FALLBACK`；新题普通 `ask`（`payload` 键精确为 `['text']`、无 `intent`）回复以“上一题”开头后，`tutor-message` 显示该新答疑，而卡片正文仍精确等于 `PARTIAL_FALLBACK`（`reproduced_new_ask_locked_as_prev_feedback: false`），标签 `部分达到`、原答 `QA-R1原答…`、DB 分类 `['partial']` 均保持，新题声明区显示 `服务端记录的本题帮助状态：已记录答疑帮助`（#12 保持）。截图 `shots/green_ev_s1_card_after_reload_ask.png`（卡片元素）与 `shots/green_ev_s1_after_reload_ask_full.png`（全页）已目视核对。
      2. `control_manual_switch_no_reload_ask_and_help_prefix`：不刷新对照下，新题普通 `ask`（“上一题”开头回复）与随后 `看提示` 均不改变卡片正文的 `PRIOR_A`。
      3. `auto_switch_first_screen_and_reload_boundaries`：自动 `independent` 换 `followup` 首屏（提交后先滚至 `scrollY=786` 底部）卡片自动滚入视口（`top=16.16, bottom=218.05 < innerHeight=800`，不在 `<details>` 内、在题面前），正文 `INDEP_MESSAGE`、标签 `独立表现`、原答保留、新输入为空；未穿插消息刷新后仍为 `INDEP_MESSAGE`；刷新后新题 ask（“上一题”开头）后卡片回 `INDEP_FALLBACK`（不含新答疑）。另在干净目标验证不刷新自动换题锁：自动换题后普通 `ask`（“上一题”开头）卡片保持 `INDEP_MESSAGE`，再刷新回 `INDEP_FALLBACK`。
      4. `explicit_advance_intent_and_non_prefix_reply`：UI 点击 `继续：换一道 K1 题`（`intent='advance'`）→ `purpose='followup'`、新题 `help_state='none'`，**模型调用增量精确为 0、曝光增量精确为 0**；上一题卡保持 `PRIOR_INDEP` 与 `本题暂无已记录帮助`，不被后续非前缀答疑覆盖，刷新后回 `INDEP_FALLBACK`。
    - 全局安全账本（GREEN）：非回环请求 **`0`**、`pageerror` **`0`**、浏览器 console error **`0`**；`FakeTransport` 调用 **`20`** 次与 `llm_attempts` **`20`** 行完全一致（`succeeded=20`，`SUM(total_tokens)=2400=120×20`，`provider` 与 `request_model` 各仅 1 种），`socket_guard_blocks=[]`（**零真实付费模型调用**）。
- **临时资源清理与保护资源终检**：
  - 自建全部后端与 `vite preview` 进程已停止，所有本轮临时端口经 `lsof -iTCP:<port> -sTCP:LISTEN` 检查均无监听；临时 PG 容器 `swa-qa-r1fix-pg-c1a84a` 已 `docker rm -f` 删除（`docker ps -a --filter name=swa-qa-r1fix` 为空）。
  - 业主服务与进程未动：`18742`（PID `72909`，启动 `Dec 24 23:29:17`）、`18472`（PID `24404`，启动 `Dec 25 07:30:49`）、`15472`（PID `61197`）监听 PID 与启动时间前后完全一致，业主 worker PID `24400` 未动；业主数据库 `15472` 从未被连接。
  - `apps/web/dist` 未替换，SHA-256 校验 `OK`；HEAD 仍为 `76c2d3d4753bdb5a0ce25ff7b298e446949f144b`，未 commit、未 push、未建 PR，未评论或关闭任何 Issue（`gh` 仅只读查询）。

#### 5. 本轮模型运行证据、遗留事项与下一步

- **模型/思考强度/1M 上下文证据**（归档 `/tmp/swa-qa-r1-fix-11/model-evidence.json`）：
  - Session ID `session_cbf3aa28-b35d-4337-b646-5a87883128f0`，会话目录 `~/.kimi-code/sessions/wd_study-with-ai_74294ca5d9fb/session_cbf3aa28-b35d-4337-b646-5a87883128f0/`；Bash 父进程链核对本会话进程为 `kimi-code`（PID `98303`）。
  - 环境变量：`KIMI_MODEL_THINKING_EFFORT=max`、`KIMI_MODEL_MAX_CONTEXT_SIZE=1048576`（= 1 MiB，1M 上下文）。
  - 运行日志 `logs/kimi-code.log` 全程唯一 1 条 `llm config`：`2026-12-25T15:37:56.858Z INFO llm config turnStep=0.1 provider=openai model=k3.2-flash modelAlias=kimi-code/k3.2-flash thinkingEffort=max systemPromptChars=29991 toolCount=27`（无中途换模型或改思考强度记录；截至终检抽样 `llm request`/`llm response` 各 53 条一一对应）。
  - `agents/main/wire.jsonl`：截至终检抽样 53 条 `usage.record` 的 `model` 集合仅为 `["kimi-code/k3.2-flash"]`，52 个 `step.end` 的 `model` 集合仅为 `["k3.2-flash"]`，含 53 个实际模型 `think` 思考块。`profile.bind` 中的 `thinkingEffort: "high"` 为会话启动时从 `config.toml` 全局 `[thinking] effort` 写入的初始快照（早于 `KIMI_MODEL_THINKING_EFFORT=max` 环境变量覆盖生效），与独立 QA 报告 §1 口径一致。`config.toml` 中 `[models."kimi-code/k3.2-flash"]` 配置 `model = "k3.2-flash"`、`max_context_size = 1048576`。
  - `AGENTS.md` 的委派规则约束 Codex 编码委派；本会话本身即 Orca 直接启动的本地 Kimi Code 开发 worker，按任务要求“亲自执行、不派生子代理”，全程未调用 Agent/AgentSwarm 或任何子模型。
- **遗留事项（已知边界，非阻断）**：
  1. 无可靠内存快照时卡片正文展示分类安全说明而非上一题导师逐字原文：手动换题+刷新后（服务端 `goal.message` 是手动换题通知或后续新题消息），以及自动换题刷新后再发生新题消息时，卡片正文显示 `previousAttemptFallbackExplanation`（含“原答与结论以服务端记录为准”），这是 Issue #11 允许且任务要求保留的安全兜底，原答与分类标签始终精确来自服务端。
  2. 同题内（未换题、`belongsToCurrentTask=true`）导师后续回复/帮助更新该题 `attemptFeedbackById` 的既有行为按 QA 报告 §5 结论原样保留，未改动。
  3. 本机 `18742` 仍伺服旧版 `index-uGWijhpD.js`（未替换 `apps/web/dist`、未重启业主服务）；真实付费 DeepSeek 对“这题跟上一题有什么区别”回答以“上一题”开头的线上概率未做抽样（全程 0 真实模型调用，QA-R1 为前端确定性状态逻辑，FakeTransport 已确定性验证）。
- **下一步**（以下为 QA-R1 编码自验时点交接计划，**第 1、2 步现已执行完毕：#11 已通过最终独立 QA 复验并由协调者关闭，最新下一步见下一节收尾记录**）：
  1. **独立 QA 对 #11 做快速复验**（重点：QA-R1 三步复现序列在真实浏览器 `page.reload()` 后卡片正文不回显新答疑；不刷新锁定、自动换题首屏与滚动/刷新、原答/分类、#12 中文标签与显式 `intent` 语义无回归，且零非回环/零 `pageerror`/零真实付费模型）。复验可重新从当前工作区构建至 `/tmp` 新目录，或参考 `/tmp/swa-qa-r1-fix-11/e2e/` 的脚本独立编写断言。
  2. **独立 QA 复验通过后**，由协调者在 GitHub 关闭 **#11** 并附修复与验证证据（同步 Orca 事项）；若复验发现问题，退回本地 Kimi Code 修复补测。是否提交/推送、替换 `dist` 发布到 `18742` 与处理 `#1` 仍由协调者/业主另行决策。

### 2026-12-26 #11 最终独立 QA 复验通过与收尾状态（#2–#12 全部 CLOSED，提交/发布待决策）

> 本节为文档收尾记录（仅修改文档，**未改任何生产代码或测试**）。该收尾时点未 `git commit` / `git push`（故下文记录的 `HEAD=76c2d3d`、工作区未提交均为该时点快照）；其后修复代码/测试/文档已提交为 `b8cb774965c2bec7ecfa299cfedffabeda6d427c` 并推送 `origin/main`，详见下文「2026-12-26 工作台修复提交与推送记录」。全程未创建 PR、未评论或关闭任何 GitHub Issue、未修改或重启业主服务、未替换 `apps/web/dist`。

#### 1. 最终独立 QA 结论与 GitHub 实际状态（只读核对）

- **最终独立 QA 报告**：`/tmp/swa-qa-r1-reverify/qa-r1-reverify-report.md`（独立 QA worker `task_afc03ca8a61d`，亲自执行且未派生子代理）。结论：**#11（含其修复过程中发现的 QA-R1 残留边界）通过本轮全部独立复验，QA 建议可关闭并由协调者执行关闭；协调者已在 GitHub 关闭 #11**。
- **GitHub Issue 实际状态**（本轮收尾用 `gh issue view` / `gh issue list` 只读核对）：
  - **#11 `CLOSED`**（`[P3] 上一题反馈卡被换题通知或新答疑覆盖`）、**#12 `CLOSED`**（`[P3] 普通答疑后的帮助状态显示英文 ask`）。
  - **#2–#12 现已全部 `CLOSED`**；GitHub 当前唯一 `OPEN` 的 Issue 是 **`#1`**（`[QA] 工作台分阶段改版独立验收缺陷汇总`，即发布决策/验收汇总单）。
- **保护约束**：本轮未触碰业主服务 `18742`（PID `72909`）、`18472`（PID `24404`）、`15472`（PID `61197`）与业主 worker（PID `24400`），未访问业主数据库 `15472`，`apps/web/dist` 三文件 SHA-256 未变，HEAD 仍为 `76c2d3d4753bdb5a0ce25ff7b298e446949f144b`。

#### 2. #11 最终独立 QA 验证数据（QA 独立实测）

- **Vitest 60/60 与静态检查**：
  - `npm test`（`vitest run`）**5 个文件 60/60 通过**（退出码 `0`）：`workbench.test.tsx` 29、`issue-regressions.test.tsx` 4、`workbench-touch-entry.test.tsx` 5、`workbench-feedback.test.tsx` 10、`issue-11-12-regressions.test.tsx` **12**（原 #11 4 + #12 3 + 新增 QA-R1 5）。日志 `/tmp/swa-qa-r1-reverify/logs/vitest-all.log`。
  - 原 4 个测试文件（48 项）SHA-256 对照 `/tmp/swa-qa-final/workspace-snapshot-1617.sha256` **4/4 全部 MATCH**（逐字节未变）。
  - `npm run typecheck` 与 `npx tsc --noEmit --incremental false` 退出码均为 `0`。
  - QA 独立复跑 Vitest RED（在 `/tmp` APFS clone 副本仅替换为哈希校验过的修复前 `controller.ts`，SHA `35fc2756…`）：**`4 failed | 8 passed (12)`**，4 项失败全部为新增 QA-R1 测试且精确失败于目标缺陷断言（QA-R1 主复现收到新答疑而非 `PARTIAL_FALLBACK`、帮助/过渡前缀收到 `上一题相关的提示…`、自动换题前缀答疑后刷新收到新答疑而非 `INDEP_FALLBACK`、`previousAttemptFeedbackText` 纯函数收到新答疑），第 5 项不刷新对照如预期通过（`logs/vitest-red-r1.log`）。上一轮 P1/P2 探针在当前代码 **2/2 通过**。
- **正式构建一致性**：QA 独立执行 `npm run build -- --outDir /tmp/swa-qa-r1-reverify/build/formal --emptyOutDir` 退出码 `0`，产物 **`index-ox7HoIwc.js`**（311,895 B，SHA-256 `f9fe2c1a6f958c275680f29e762d36bf961131ebe80759b56f318e4566b5fc64`）与 `index-DLj4PMeD.css`（SHA-256 `2e279d4b25569ce5423716a2fabc76f49fab6abfa39346d9579f7cd93abc553b`），与编码方工程自验 bundle 名及 SHA 完全一致。后端 `apps/learning` 43 个代码/测试/SQL/toml 文件 SHA-256 与基线 100% 相同，沿用既有后端全量 **222/222（0 跳过）** 结论。
- **真实 Chrome 全场景通过（真实 Chrome + Live 学习 API + 独立 PostgreSQL + FakeTransport）**：
  - 环境：真实 Google Chrome `159.0.8154.113`（死代理 `127.0.0.1:9` + `context.route` 非回环白名单 + `service_workers="block"`）；自建 tmpfs `postgres:18-alpine` 容器 `swa-qa-r1rev-pg-b7bdb6`（随机回环端口 `127.0.0.1:63298` ≠ `15472`，`study_p1_test` 角色 `f|f|f`），每轮全新 DB 并 `migrate.run_migrations`；`create_app` + `uvicorn` 真实 API，后台 `worker.run_once(..., transport=FakeTransport)`（纯内存 `HttpResponse`、`total_tokens=120`，无 socket 连接，进程 `socket.connect`/`connect_ex` 非回环守卫）。
  - **GREEN 结果**（`results-green.json`、`logs/chrome-green.log`，全新干净库 `swa_qa_r1rev_green_test`，`index-ox7HoIwc.js`）：**4/4 主场景 + 补充跃迁探针 + 安全核验全部 `pass: true`，`all_pass: true`，套件退出码 `0`**：
    1. `qa_r1_manual_switch_reload_ask_prev_prefix`（QA-R1 核心与扩展）：手动换题+`reload()` 后卡片为 `PARTIAL_FALLBACK`；连续 3 次普通 `ask`（payload 键精确只有 `['text']`，前两次回复以“上一题”开头，第三次非前缀）及再次 `reload()` 后卡片正文**全部保持 `PARTIAL_FALLBACK`**，`tutor-message` 正常显示新答疑；上一题卡仍显示 `本题暂无已记录帮助`（与当前题 `已记录答疑帮助` 区分正确）；DB `classification=['partial']`、attempt 数 `1`、3 条曝光均为 `ask`/`delivered`。
    2. `p1_no_reload_lock_and_explicit_intent`：不刷新时 `ASK_PREV_1` 前缀答疑后卡片保持 `PRIOR_A`；已有 `ask` 曝光任务上显式 `intent='advance'`（API 202）→ `followup`、`help_state='none'`、**模型调用增量 0、曝光增量 0**，多跳后卡片仍保持 `PRIOR_A` 与原答。
    3. `auto_switch_first_screen_scroll_chat_and_cold_reload`：滚至底部（`scrollY=786`）自动换 `followup` 后卡片自动滚入视口（`top=16.16, bottom=218.05 < 800`，在题面前、不在 `<details>` 内），正文 `INDEP_MESSAGE`、标签 `独立表现`、原答保留、新输入为空；前缀答疑后保持 `INDEP_MESSAGE`，再刷新变为 `INDEP_FALLBACK`（不含新答疑），再发前缀答疑仍 `INDEP_FALLBACK`。
    4. `i12_labels_and_ui_explicit_recheck_spotcheck`：#12 声明区、导师面板与结果页 `已记录答疑帮助` 无回归；UI 显式复核 `intent='recheck'` 恰好 1 次 POST、模型与曝光增量 `0`，卡片保持 `PRIOR_A`。
    5. 补充探针 `transition_boundaries_cold_load_and_reload_during_pending_submit`：① 自动换题后未穿插消息直接刷新显示精确 `INDEP_MESSAGE`，随后前缀答疑回退为 `INDEP_FALLBACK` 不回显新答疑；② 提交在途（worker 暂停）时整页刷新再恢复 worker 完成自动换题，前端在本会话内观察到合法“刷新后 task 1 → task 2”跃迁并正确锁定 `INDEP_MESSAGE`、后续前缀答疑不改写（证明收窄未误伤合法跃迁）。
  - **RED 对照**（`results-red.json`，修复 QA-R1 前构建 `index-BH5mMXEz.js` SHA `e87f5d8b…`，全新库 `swa_qa_r1rev_red_test`）：QA-R1 主场景与自动换题“前缀答疑后刷新”场景按预期失败（卡片被新答疑覆盖），不刷新、#12 等已修好基线场景通过。
- **安全与账本核对（GREEN 最终干净轮，QA 报告 §4.3）**：
  - **非回环请求 `0`**、**`pageerror` `0`**（另浏览器 console error `0`）。
  - **`FakeTransport` 收到 27 次调用，`llm_attempts` 共 27 行，逐笔一致**：`succeeded=27`、`SUM(total_tokens)=3240 = 120×27`、`provider` 全为 `deepseek`、`request_model` 全为 `deepseek-flash`，`ledger_match: true`；socket 守卫拦截非回环外连 `0`，即 **0 真实付费模型**（RED 轮亦安全全过：FakeTransport `24` 次 = 账本 `24` 行、`2880` token）。
  - 证据索引（全部在 `/tmp/swa-qa-r1-reverify/`）：报告 `qa-r1-reverify-report.md`，结果 `results-red.json` / `results-green.json`，日志 `logs/`（含 `typecheck.log`、`vitest-all.log`、`vitest-red-r1.log`、`chrome-green.log`），截图 `shots/green_qa_r1_after_ask1_card.png`、`shots/green_qa_r1_after_ask1_full.png`、`shots/green_reload_during_submit_transition_locked.png` 等，构建 `build/formal/`。

#### 3. 维护提示（保留 QA 报告 §6 第 5 条）

- **前端精确换题文案集合与后端文案硬编码耦合**：`apps/web/src/controller.ts` 中的 `LIVE_AUTO_SWITCH_FEEDBACK_MESSAGES`（5 句精确文案）与后端 `apps/learning/learning/live_runtime.py` `_safe_submit_message`（757–766 行）的返回值逐字对应，`REPLAY_SUBMIT_FEEDBACK_PREFIX` 与 `k1.py` `submit_feedback_message`（215–226 行）格式对应，二者均为前端硬编码精确匹配。
- **同步回归要求**：**未来后端修改 `_safe_submit_message` 或 `submit_feedback_message` 文案时，必须同步更新前端上述常量，并同步更新相关回归测试断言（`issue-11-12-regressions.test.tsx`、`workbench-feedback.test.tsx` 等）**。若未同步，无可靠快照时的回退表现仅为安全分类说明（`previousAttemptFallbackExplanation`），**不会导致新答疑冒充上一题反馈**，但精确换题反馈原文的识别与沿用会退化为分类兜底说明。

#### 4. 遗留说明与下一步（提交已完成，发布与 `#1` 待决策）

- **非缺陷的展示边界**：无可靠内存快照（如整页刷新）且服务端 `goal.message` 已被新题消息覆盖时，卡片正文按设计显示分类安全说明而非上一题导师逐字原文（QA 报告 §6.3 确认符合 Issue #11 原文要求）；后端全量测试 222/222 按规则沿用未重复执行，Replay 模式由 Vitest 60/60 覆盖未单独跑真实 Chrome（QA §6.4）。
- **代码已推送 ≠ 本机或线上已发布**：`18742` 仍伺服旧版 `index-uGWijhpD.js`（`apps/web/dist` 三文件 SHA-256 未变、服务未重启）；本轮修复代码、测试与相关文档已提交为 `b8cb774965c2bec7ecfa299cfedffabeda6d427c` 并推送 `origin/main`（外加随后的独立文档提交），工作区仅保留未跟踪的 `output/playwright/p3-desktop.png` 与 `p3-mobile.png`。
- **下一步（发布与汇总单待决策，由协调者与业主决定）**：
  1. ~~修复代码与文档提交并推送 `origin/main`~~ —— **已完成**：修复提交 `b8cb774965c2bec7ecfa299cfedffabeda6d427c` 普通推送成功（`76c2d3d..b8cb774`），独立文档提交随后普通推送（见下一节）。
  2. 是否替换 `apps/web/dist` 并将本机 `18742` preview 更新/重启为新版产物（以及发布后的线上冒烟复验与是否部署到正式环境）。
  3. 仍 `OPEN` 的 **`#1`** 发布决策/验收汇总单如何处理（保留待发布完成后关闭，或另行决策）。
  4. 其余既有独立事项（Kimi 产品 API 权限与 Key、DeepSeek 终验批次实扣对账、P4 续学与 P4/P5 验收）继续按各自完成标准验收，不因 #2–#12 关闭而自动视为完成。

### 2026-12-26 工作台修复提交与推送记录（origin/main）

本节由 Orca 派发的本地 Kimi Code 提交/推送 worker（`task_16dd16701dc5`）亲自执行并记录，未派生子代理；提交前未修改任何产品实现或测试。

- **会话模型 / 思考强度 / 1M 上下文运行证据**：
  - Session ID `session_0c805287-f3ef-4236-9179-1224ac4d6d23`（`KIMI_CODE_SESSION_ID`），会话目录 `~/.kimi-code/sessions/wd_study-with-ai_74294ca5d9fb/session_0c805287-f3ef-4236-9179-1224ac4d6d23/`；Bash 父进程链核对本会话进程为 `kimi-code`（PID `30484`）。
  - 环境变量：`KIMI_MODEL_THINKING_EFFORT=max`、`KIMI_MODEL_MAX_CONTEXT_SIZE=1048576`（= 1 MiB，1M 上下文）；`~/.kimi-code/config.toml` 中 `[models."kimi-code/k3.2-flash"]` 配置 `model = "k3.2-flash"`、`max_context_size = 1048576`。
  - `logs/kimi-code.log` 核对时全程唯一 1 条 `llm config`：`2026-12-25T16:26:43.950Z INFO llm config turnStep=0.1 provider=openai model=k3.2-flash modelAlias=kimi-code/k3.2-flash thinkingEffort=max systemPromptChars=29991 toolCount=27`（无改模型/改档行）。
  - `agents/main/wire.jsonl` 核对时 `usage.record` 的 `model` 集合仅为 `["kimi-code/k3.2-flash"]`，`step.end` 的 `model` 集合仅为 `["k3.2-flash"]`。`profile.bind` 的 `thinkingEffort: "high"` 为启动时 `config.toml` 初始快照（早于 `KIMI_MODEL_THINKING_EFFORT=max` 环境变量覆盖），与独立 QA 报告 §1 口径一致。结论：全程为 **Kimi K3.2 Flash（`kimi-code/k3.2-flash`）、思考强度 `max`、1M 上下文**。
- **远端历史与提交前检查**：
  - 推送前本地 `HEAD`、`origin/main`、`git ls-remote origin refs/heads/main` 均为基线 `76c2d3d4753bdb5a0ce25ff7b298e446949f144b`，`git fetch origin` 后核对远端历史一致、无分叉。
  - 未暂存 `git diff --check` 退出码 **`0`**；按显式 22 文件清单暂存后 `git diff --cached --check` 退出码 **`0`**，暂存清单与候选清单逐项一致（16 修改 + 6 新增，`+3388/-100`）。
- **敏感检查与排除项**：
  - 对全部 22 个候选文件做正则扫描（OpenAI/DeepSeek 风格 `sk-` 密钥、GitHub token、AWS key、私钥块、`Bearer`、API key/密码/token 赋值、JWT），共 5 处命中且全部为测试假数据：`apps/learning/tests/test_workbench_advance_intent.py` 的 `sk-test-FAKE-WBREV-DS-KEY`（1 处）与 4 个前端测试文件中的 `test-only-token-alice`（各 1 处）。
  - 未纳入任何 `.env`、凭据、真实 token、真实用户数据、本机运行状态、日志、sqlite/数据库文件或临时 QA 证据。继续排除 `output/playwright/p3-desktop.png` 与 `output/playwright/p3-mobile.png`（两张旧 QA 截图保留本地未跟踪；`output/playwright/.playwright-cli` 为空目录，Git 不跟踪）。
- **两个提交与普通推送结果**（均无强推、无 `reset`/`clean`、无历史改写、无自动 rebase/合并、未创建 PR）：
  1. **修复提交** `b8cb774965c2bec7ecfa299cfedffabeda6d427c`：首行 `Fix workbench QA issues #2-#12, feedback attribution, and help labels`。普通 `git push origin main` 输出 `76c2d3d..b8cb774  main -> main`、退出码 `0`。推送后 `git rev-parse HEAD`、`origin/main`、`@{u}` 与 `git ls-remote origin refs/heads/main` 均为 `b8cb774965c2bec7ecfa299cfedffabeda6d427c`；`gh api repos/HenryLiang/study-with-ai/commits/b8cb774965c2bec7ecfa299cfedffabeda6d427c` 与 `branches/main` 均返回同一 SHA，仓库 `PUBLIC`（`https://github.com/HenryLiang/study-with-ai`），GitHub 可见。
     - **文件范围（22 个）**：后端 `apps/learning/learning/{domain.py,live_runtime.py,schemas.py}`、`apps/learning/tests/test_workbench_advance_intent.py`（新增，6 项）、`apps/learning/README.md`；前端 `apps/web/src/{controller.ts,labels.ts,styles.css}`、`apps/web/src/components/{ActivityPanel.tsx,GoalEntry.tsx,SubmissionResult.tsx}`、`apps/web/src/feedback.css`（新增）、`apps/web/tests/replayBackend.ts` 及 4 个前端测试文件（`issue-regressions.test.tsx`、`workbench-feedback.test.tsx`、`workbench-touch-entry.test.tsx` 新增，`issue-11-12-regressions.test.tsx` 新增）、`apps/web/README.md`；根 `README.md` 与文档 `docs/engineering/first-loop/{contracts.md,delivery.md}`、`docs/product/learning-workbench.md`。（注：上述 4 个前端测试文件相对原基线 `76c2d3d` 均为新增；`workbench.test.tsx` 本轮未改。）
  2. **独立文档提交**：仅修改 `README.md` 与 `docs/engineering/first-loop/delivery.md`，提交信息 `Update README and delivery docs with fix push evidence`，同样以普通 `git push origin main` 推送。推送完成后最终核对本地 `HEAD`、`origin/main`、`@{u}`、`git ls-remote origin refs/heads/main` 与 GitHub API `main` 分支 SHA 全部一致（实测值在 worker_done 汇报中给出）。
- **最终 QA、真实 Chrome 与账本证据（沿用独立 QA 结论，提交内容与其核验工作树一致）**：
  - 前端 Vitest **5 文件 60/60 通过**（29 + 4 + 5 + 10 + 12），类型检查与非增量 `tsc` 退出码均 `0`；后端 `apps/learning` 43 个代码/测试/SQL/toml 文件哈希未变，沿用独立 QA 实测 **222/222（0 跳过）**。
  - 真实 Chrome `159.0.8154.113` + Live API/worker + 独立 tmpfs PostgreSQL + 纯内存 `FakeTransport`：**4/4 主场景 + 补充跃迁探针 + 安全核验全部通过（`all_pass: true`）**；`FakeTransport` **27 次调用 = `llm_attempts` 27 行**（`succeeded=27`、`SUM(total_tokens)=3240=120×27`、`ledger_match: true`），**0 非回环请求、0 `pageerror`（另 0 console error）、0 真实付费模型**。报告 `/tmp/swa-qa-r1-reverify/qa-r1-reverify-report.md`。
  - GitHub Issue 状态在推送后再次用 `gh issue list` 只读核对：**#2–#12 全部 `CLOSED`**，唯一 `OPEN` 为 **`#1`**（`[QA] 工作台分阶段改版独立验收缺陷汇总`）。本次任务未评论、未编辑、未关闭任何 Issue，未建 PR。
- **受保护资源与未发布边界**：`18742`（PID `72909`）、`18472`（PID `24404`）、`15472`（PID `61197`）与业主 worker（PID `24400`）的 PID 与启动时间均未变，业主数据库未访问；`apps/web/dist` 三文件 SHA-256 未变（仍为 `index-uGWijhpD.js` / `index-C9pNvlvc.css`），`18742` 仍伺服旧版。是否替换 `dist` 发布 `18742`、是否部署正式环境以及 `#1` 处理方式仍待业主/协调者决策。

## 下一步与完成标准

|事项|依赖与完成标准|
|---|---|
|工作台 #2–#12 修复已推送 `origin/main`；`18742` 发布与 `#1` 待决策|#2–#12 均已通过独立 QA 并全部 `CLOSED`（#11 最终 QA 报告 `/tmp/swa-qa-r1-reverify/qa-r1-reverify-report.md`：前端 60/60、后端沿用 222/222、真实 Chrome 全场景、FakeTransport 27 次 = 27 行账本 `3240` token、0 非回环/0 `pageerror`/0 真实付费模型）。修复提交 `b8cb774965c2bec7ecfa299cfedffabeda6d427c` 及独立文档提交已普通推送至 `origin/main`；`18742` 仍伺服旧版 `index-uGWijhpD.js`。剩余待业主/协调者决策：是否替换 `apps/web/dist` 并更新 `18742`（含发布后冒烟）、是否部署正式环境，以及 `#1` 汇总单处理方式；维护时注意前端 `LIVE_AUTO_SWITCH_FEEDBACK_MESSAGES` 与后端 `_safe_submit_message` 文案同步回归。|
|试用易用性，建议优先评审|业主确认本轮范围和优先级，先评审固定题域入口与交卷后首屏，再决定是否一并调整三栏与帮助入口。用有提示、无提示和交卷后刷新三条路径，请首次试用者在没有口头引导时说出当前任务并找到下一步，逐项记录上述检查结果。|
|P4 真实续学验收|用与开发不同的题目运行 L01–L03、L07、L08 及 L06 的 K1 更正恢复部分。关闭全部应用进程、保留数据库，重启后打开同一目标，核对原答、帮助记录、撤回的评估证据和续学停点。记录运行号、答卷校验、模型结果、已知失败和待核项。见[首轮验收清单](README.md#6-验收清单)。|
|Kimi 产品 API 与默认模型待办|取得授权并在本机注入产品 Key，先用只读接口验证模型可用，核对费率并补齐应用计价，再按批准预算验收导师出题、独立评估和交卷后导师动作。记录回执、应用用量和供应商账单粒度。完成默认配置及相关学习功能回归后再确认切换。对应 Orca 事项 #3。|
|DeepSeek 终验批次实扣|使用只读账单或业主脱敏导出，匹配 12 月 25 日 P3 终验对应的账户、项目和时间窗口。逐项核对请求量、分项 token 和金额，记录可对齐的最细粒度以及差异原因。对应 Orca 事项 #4 的 e90，剩余在线边界由业主决定是否安排补验。|
|正式用户与云端发布|确认首批用户、开放目标范围、正式入口与发布方式，随后独立验收生产身份与隔离、隐私、部署恢复及成本记录。真实学习效果按独立达标、迟延迁移及复访记录。见[待决策索引](../../decisions/README.md#后续待决策)及[试用方案](../../operations/evaluation.md)。|

## 工程维护范围

后端已从[代理模块](../../../apps/learning/README.md)开始，其他目录按实际交付建立。公共领域资料仍由 content 维护，运行系统引用已发布的版本。不要向浏览器静态发布含教案答案的整个目录。

|建议路径|维护范围|
|---|---|
|apps/web/|浏览器视图、交互、公开数据类型和页面测试|
|apps/learning/|同一 Python 工程下的 API、执行器、领域逻辑、模型接入、实验工具与迁移|
|apps/learning/tests/|领域单测、真实数据库集成测试、模型替身和故障测试|
|tools/model-eval/|离线盲评工具、虚构样例和单测。供应商原始响应与凭据留在受控环境|

**P1 的第一个可演示动作**　通过本机 HTTP 接口提交一个目标，得到运行号和版本。提交相同请求两次只产生一个目标。停止执行器后重启，原运行能继续。快照标明回放模式。接入真实模型后再验收教学。

### 接口对照

|操作|持久化要求|失败时的用户体验|
|---|---|---|
|创建目标、提交事件|同一所属用户下事件标识唯一，已接收事实和待处理运行原子提交|重复请求复用原运行，冲突保留未发输入|
|轮询和读取快照|纯读，返回公开活动、版本、帮助情况和可继续项|断线恢复读最新快照，禁止自动重答|
|保存草稿|草稿版本独立于教学版本，绑定题目版本|版本冲突时保留两份可对照内容|
|查看帮助|先记录暴露条件再交付提示，展示不确定时保守复核|刷新不能把已辅导答题重置为独立|
|更正与恢复|原答不变，撤回依赖它的推断，保存返回点，复核后只弹栈一次|晚到结果不能覆盖更正，重启不能重复训练或评分|

## 回归和交付纪律

1. 先回归[原始实验与证据校验](verify.py)和[补充 K1 测试](test_k1.py)。它们是行为参照，不直接充当线上评分器。
2. 使用全新测试库并行提交同一事件，再让后一版本的更正抢在旧评分返回前生效。断言作答只有一条、独立判断未恢复、重试有明确状态。
3. 分两个本地测试身份交叉请求目标、运行、题面和草稿。检查浏览器缓存、错误信息和响应，均不得泄露另一人的内容、隐藏标准或密钥。
4. 对同一用户分别验收正确、错误、提示后正确、用户纠正、模型超时和无效引用。逐条检查是应用拒绝异常、模型真实识别，还是人工复核。
5. 每次交付列明实现范围、实际执行的验证、关键观察、阻塞与未验证事项。测试替身通过、真实模型联调通过、学习者独立达标三项分别报告。未授权不提交或推送代码。
