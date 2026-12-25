# Study with AI · K1 学习工作台（P3）

依据 [D024](../../docs/decisions/d024-mvp-stack.md)、[首轮接口契约](../../docs/engineering/first-loop/contracts.md)、[实施清单](../../docs/engineering/first-loop/delivery.md) 和 [首轮设计](../../docs/engineering/first-loop/README.md) 实现。接口字段与事件语义已逐项核对 `apps/learning/learning/{api,schemas,domain}.py`。

视觉与信息顺序落实 [k1-workbench-prototype.html](../../docs/product/prototypes/k1-workbench-prototype.html)：固定主题为「目标词概率与训练损失」，单栏突出当前活动，首次进入、做题、求助、提交后反馈、继续/复核各有清楚说明和唯一主操作。导师、地图、原答和运行诊断按需展开。原型中的预置题目、答案数组、固定反馈与浏览器掌握状态一律未复制；只渲染真实接口返回的公开字段。

## 范围

- **包含**：固定题域「目标词概率与训练损失」（K1）。以默认目标原话开始、按 `goal_id` / URL 打开目标、只读快照与运行轮询、公开讲解（`teach`）与题面（`assessment`）、方向与理由、独立草稿版本、帮助（`hint/example/review`）、答疑（`ask`）、提交（`submit`）、提交后结果与只读原答、继续/复核、更正（`correct`）、暂停/继续（`pause/resume`）、失败重试（`retry`）及可选目标调整（`change_goal`）。自由编辑的目标原话只作学习动机记录，不会切换课程。
- **不包含**：K2/K3、参数实验与项目编辑器、生产登录体系、跨设备同步、部署脚本、真实模型或供应商密钥配置。

## 环境

- 实测环境：Node `v26.1.0`、npm `11.13.0`（`package.json` `engines.node` 为 `>=22.12.0`）。
- 运行时依赖只有 `react`、`react-dom`；构建与测试为 `vite`、`@vitejs/plugin-react`、`typescript`（5.9.x）、`vitest`、`jsdom`、`@testing-library/*`。
- 版本锁定在 `package-lock.json`；干净安装使用 `npm ci`。

## 本机启动（回放模式，不调用任何真实模型）

### 1. 启动后端 PostgreSQL、API 与执行器

先按 [apps/learning/README.md](../learning/README.md) 准备独立的本地 PostgreSQL（角色与库名 `study_p1_dev`，推荐非超级用户角色）。以下命令在 `apps/learning` 目录执行，假设 `DATABASE_URL` 已指向你的本地开发库：

```bash
cd apps/learning

# 首次需要时先执行 uv sync --locked；已同步过可直接使用锁定的虚拟环境
export DATABASE_URL='postgresql://study_p1_dev:<本机密码>@127.0.0.1:55433/study_p1_dev'
# 明确使用 P1 固定回放，避免在线模式：replay 不调用任何模型，也不需要供应商 API key
export LEARNING_MODE=replay

uv run --locked python -m learning.migrate

# 首次创建身份：输出的 token 只展示一次，请自行保存在终端/密码管理器中
uv run --locked python -m learning.user

# 终端 A：启动学习 API（默认 127.0.0.1:8000）
uv run --locked uvicorn learning.api:app --host 127.0.0.1 --port 8000 --no-access-log
```

终端 B（同一 `DATABASE_URL` 与 `LEARNING_MODE=replay`）：

```bash
cd apps/learning
export DATABASE_URL='postgresql://study_p1_dev:<本机密码>@127.0.0.1:55433/study_p1_dev'
export LEARNING_MODE=replay
uv run --locked python -m learning.worker
```

> 只启动 API 而不启动 worker 时，事件会停留在 `received/running`，前端只轮询、不会替你重复提交。需要分步观察时可停掉常驻 worker 并改用 `uv run --locked python -m learning.worker --once`。

### 2. 启动前端工作台

在 `apps/web` 目录：

```bash
npm ci
npm run dev
```

浏览器打开 `http://127.0.0.1:5173/`：

1. 输入上面 `python -m learning.user` 签发的**既有 token**（恢复同一学习历史不要反复新建身份；每个身份只看到自己的目标）。
2. 首屏确认固定主题「目标词概率与训练损失」，使用默认目标原话点击「开始这项学习」。编辑原话只记录学习动机，不改变题域；无关内容会明确提示开始后仍进入固定主题。已有学习则在「打开已有目标」输入 `goal_id`。
3. 也可直接访问 `http://127.0.0.1:5173/?goal_id=<goal_id>`：先输入该目标所属身份的 token，页面自动只读拉取快照恢复。

如 API 不在 `127.0.0.1:8000`，启动前端时指定代理目标（Node 服务端变量，不带 `VITE_` 前缀，不会注入浏览器包）：

```bash
SWA_API_PROXY_TARGET=http://127.0.0.1:8010 npm run dev
```

### 生产构建与预览

```bash
npm run build     # tsc --noEmit + vite build，输出到 dist/
npm run preview   # 本机 127.0.0.1:4173，同样代理 /v1；可用 SWA_API_PROXY_TARGET 覆盖后端地址
```

已有本机 preview 正在伺服 `dist` 时，后续发布前端修复可由发布者构建并替换这些静态文件，用户刷新页面后取得新 bundle。API、worker 和 PostgreSQL 可继续运行，数据库无需迁移；同源同标签页的 `swa.sessionToken`、URL `goal_id` 和仍未提交的会话草稿可沿用。已打开但未刷新的页面仍运行旧 bundle。构建前应确认 preview 的伺服目录，避免意外更新正在试用的入口。

## 已接入的真实接口（与 `schemas.py` / `domain.py` 对照）

浏览器只请求同源 `/v1`，由 Vite `server.proxy` / `preview.proxy` 转发到本机 API。所有请求带 `Authorization: Bearer <token>`、`credentials: 'omit'`、`cache: 'no-store'`。

|调用|前端用途|响应与处理|
|---|---|---|
|`POST /v1/goals`|建立目标（`event_id`、`text`、`locale: 'zh-CN'`）|202 取 `goal_id` 写入 `?goal_id=`（`history.replaceState`），随后只读拉快照并跟踪返回的 `run_id`|
|`GET /v1/goals/{goal_id}`|打开/恢复快照、事件受理后刷新、轮询终态后重读、冲突重读|200 白名单解析 `SnapshotOut`；纯读，不触发任何提交|
|`GET /v1/goals/{goal_id}/runs/{run_id}`|轮询非终态运行（`received`/`running`）|200 读取 `RunStatusOut.status`；到达 `committed`/`failed`/`cancelled`/`superseded` 后重读快照一次|
|`POST /v1/goals/{goal_id}/events`|提交所有学习事件|202 `{run_id, revision}` 后登记 `run_id` 并读快照；不假定已提交结果|
|`PUT /v1/goals/{goal_id}/tasks/{task_id}/draft`|手动与防抖自动保存草稿|200 仅更新对应 `task_id` 的 `draft_revision`（不改动学习 `revision`）|

事件信封字段严格按 `EventIn`（`extra="forbid"`）构造：

- `submit`：`task_id`、`task_version` + `{ direction: 'up'|'down', text, declared_help: 'none'|'guessed'|'external_help' }`。`text` 非空且 ≤ 4000 字。
- `help`：`task_id`、`task_version` + `{ kind: 'hint'|'example'|'review' }`（界面按 `controls` 中的 `help` 显示）。
- `ask`：有当前活动时携带 `task_id`、`task_version` + `{ text }`（自由答疑，不带 `intent` 键）；结果页显式换题/复核按钮发送 `{ text, intent: 'advance' | 'recheck' }`。不带 `intent` 的自由答疑保持原语义：讲解经快照 `message` 与 `current_task.helps` 呈现，提问计入 `kind='ask'` 帮助暴露，`task.help_state` 为 `'ask'`（仅有答疑帮助时）并由 `helpStateLabel` 统一显示中文标签 **`已记录答疑帮助`**（帮助项类型仍按 `helpKindLabel('ask')` 显示为 `答疑`）。显式 `intent` 表示用户点击换题/复核入口：后端不新增 `ask` 帮助曝光，`recheck` 安排 `purpose=recheck` 复核题，`advance` 安排 `purpose=followup`（巩固练习）新题，且后端从已核目录直接选未见过变式提交（显式意图本身新增模型调用为 0），新题 `help_state` 保持 `'none'`（显示 `本题暂无已记录帮助`）。
- `correct`：`{ attempt_id: latest_attempt.attempt_id, reason }`（`guessed` 或 `external_help`），不携带 `task_id`，避免更正被后续换题阻挡；`latest_attempt.corrected === true` 时不再显示更正按钮。
- `pause` / `resume`：`payload: {}`；暂停后 `goal.status === 'paused'`，禁用提交和帮助按钮（与 `_check_activity_task` 一致），但作答框仍可继续输入本地文字。
- `retry`：`{ failed_run_id: snapshot.retryable_run.run_id }`，仅在后端给出 `retryable_run` 时显示入口；`run_not_retryable` / `retry_already_scheduled` 等 409 会重读快照且不自动重试。
- `change_goal`：`{ text }`，保留当前停点并更新目标原话。

公开字段白名单见 `src/types.ts`：解析器只挑选 `SnapshotOut`、`CurrentTaskOut`、`LatestAttemptOut`、`ProgressItemOut`、`RunStatusOut`、`DraftOut` 等声明的字段，多余字段直接忽略；所有文本均通过 React 文本节点渲染（不使用 `dangerouslySetInnerHTML`、HTML 字符串或 Markdown 注入）。

## Token、幂等与恢复规则

### Token 安全

- 只通过浏览器密码框输入（可切换显示，不拦截粘贴）。**绝不**写入 URL、源码、`.env`、cookie、`localStorage` 或日志。
- 默认保存在 `window.sessionStorage` 的 `swa.sessionToken`：同标签页刷新无需重输；关闭标签页即清除，重新打开输入原 token 即可，`?goal_id=` 留在 URL 中负责恢复目标；显式点击「清除 / 更换 token」只清空本应用全部 `swa.*` 会话缓存与控制器内草稿/待确认/冲突等状态、取消在途与迟到操作并移除 URL 中的 `goal_id`（保留无关 `sessionStorage`，服务端已确认草稿仍可凭原 token 与原目标链接恢复），401 内联换 token 时须等新 token 成功 GET 同一目标（归属验证）后才重新展示快照与该目标待确认项并保留本题本地未保存输入，未验证前不显示也不允许重发旧身份记录，未归属新目标正文与未确认创建在 token 变更时立即清除、绝不跨 token 保留。
- 供应商 API 密钥完全属于后端环境，前端没有任何密钥配置项。

### 幂等键与「刷新不重交卷」

- 每次写请求用 `crypto.randomUUID()` 生成 `event_id`（长度 ≤ 128，无控制字符，满足 `EventId`）。`learning_events` 在用户内对 `event_id` 全局唯一（目标创建、事件、草稿共用命名空间），前端三类请求使用不同前缀并各自生成 UUID。
- **未确认结果的请求**（网络异常/超时无 HTTP 响应，或 `state: 'sending'` 时刷新/关闭页面）：
  - 请求发出前把**完整请求体和 `event_id`** 写入 `sessionStorage`（草稿写入 `swa.unsavedDraft:*`）。
  - 收到 202/200 后删除未确认记录；收到 401/404/409/422/503 等确定 HTTP 响应后也删除未确认记录（按对应错误处理）。
  - 页面重新加载时把遗留的 `sending` 记录视为「结果尚未确认」，**绝不自动重发 POST/PUT**。界面显示横幅，用户可选择：
    1. 只读重读快照核对；
    2. 「用原幂等键确认发送」——发送**完全相同的请求体与 `event_id`**。后端 `_dedup_lookup` 在 `expected_learning_revision` 检查之前执行，若原请求已入库会直接返回原 202/200 而不产生第二条原答或运行；若原请求未入库但版本已变，会返回 409 进入正常冲突流程；
    3. 关闭提示（不重发）。
- **页面加载、URL 恢复、换 token 后恢复、`online` 重连**：只发送 GET（快照与运行状态），不会自动重交卷或触发评分。

### 已确认原答、草稿与交卷后的下一步

- 快照 `latest_attempt` 是当前题已确认原答的基线。只有原答的 `task_id`、`task_version` 对应当前题、输入框全文仍完全一致且 `task.draft_revision === slot.baseDraftRevision`（草稿版本未推进）时，前端才将该本地槽位转为已确认并清除对应 `swa.unsavedDraft:*`；保存中或草稿冲突中的槽位不被覆盖。零版本空草稿在刷新时用当前题原答恢复已确认基线，已有显式保存草稿仍优先：外部推进 `draft_revision` 后，干净槽采用服务端草稿并同步 `baseDraftRevision`，本地脏槽保留新输入并显示冲突对照。
- 交卷在途或失败重试期间，用户改写成的新文本与原答不同，继续作为未提交输入保存在本机并随刷新恢复，不被原答或旧服务端草稿覆盖，也不会自动重交。跨 token 的清理与归属验证规则不变。
- 当前题出现已确认 `latest_attempt` 后，结果页替代默认答题表单，先显示已交卷、所选方向、理由保存状态、帮助记录、服务端结果和唯一下一步；题面与理由原文进入只读折叠记录，草稿状态在原答已确认时显示“原答已提交并保存（见上方原答）”。交卷后有新输入时结果仍留在上方，编辑区自动展开且原文与本地草稿均不丢失。导师 `assess` 分支可由后端自动安排后续题，`teach` 分支保留当前题并展示讲解。
- 结果页唯一下一步主操作按服务端分类统一：`independent` 显示“继续：换一道 K1 题”（发送 `ask` + `intent='advance'`，得到 `purpose=followup` 的巩固练习）；`assisted`、`partial`、`review` 以及 `pending`（待核）统一显示“继续：做一道复核题”（发送 `ask` + `intent='recheck'`，得到 `purpose=recheck` 的复核题，标签“复核题”与“复核任务”、标题“复核检验题”一致）。`pending` 说明文案明确区分模式：Replay 说明程序已核对方向、理由按回放规则暂缓判定故记待核（不授予掌握，非尚未评估），Live 说明评估已完成但理由依据暂未充分记待核（原答与评估均已保存，非尚未给出结论）；`pending` 不再退化为只读“刷新评估结果”。
- 页面加载、结果展示和轮询不会自动发出换题请求；显式意图按钮沿用 `type: 'ask'`、`event:ask` 单飞锁与服务端活跃 `ask` 防重，202 受理后的 `received` / `running` 全周期禁用，运行到达终态并重读后才释放；409 冲突显式重试与未确认幂等确认均保留原 `intent`。明确失败且没有活跃 `ask` 时仍可显式重试。
- 换题后当前新题尚无已确认原答时（如导师 `assess` 自动换题、复核或换题产生新题），`ActivityPanel` 在题面与答题表单上方直接展示默认可见的 `previous-attempt-feedback` 摘要卡（`已交卷` 与结论标签、`role="status"` 反馈正文、方向、帮助记录与上一题原答摘要；`latest_attempt` 属于先前任务且未更正时显示），若不在当前视口内会自动 `scrollIntoView` 滚入，新题交卷确认后让位给 `SubmissionResult`，刷新后仍默认可见；完整历史折叠 `learning-records` 仍默认折叠。卡片样式在 `src/feedback.css`（由 `ActivityPanel.tsx` 导入）。
- **上一题反馈卡正文归属锁定（#11，含 QA-R1 收窄）**：`WorkbenchController` 在 `applySnapshot`（仅单调前进的有效快照）中按 `attempt_id` 维护 `state.attemptFeedbackById` 反馈快照：当 `latest_attempt` 属于当前题且未更正、已有评估结论（`progress.basis` 含该 `attempt_id`）、无 `retryable_run` 且无在途运行（`pending_runs` 无 `received/running`）、消息非过渡/状态提示时记录；对自动换题原子提交导致首快照即已切到新题的情况，仅当①尚未锁定该 `attempt_id`、②私有字段 `previousTaskForFeedback` 记录的上一个已应用快照任务正是该 `latest_attempt` 所属任务（同一 `goal_id` 与 `task_id`/`version`，即本会话内确实观察到“从上一题任务切到新题”的跃迁，初始加载/刷新后首份快照不满足）、且③`snap.message` 通过收窄后的 `isAutoSwitchFeedbackMessage` 时才只锁一次。`isAutoSwitchFeedbackMessage` 只接受后端 `_safe_submit_message` 的 **5 句精确文案**（`LIVE_AUTO_SWITCH_FEEDBACK_MESSAGES`）或回放提交反馈精确前缀 `（回放评分替身，非真实模型评分，不授予掌握）程序核对`（且非过渡消息），不再使用裸 `startsWith('上一题')`。**维护提示（文案耦合）**：`LIVE_AUTO_SWITCH_FEEDBACK_MESSAGES` 与后端 `apps/learning/learning/live_runtime.py` `_safe_submit_message` 的 5 个分支返回值、`REPLAY_SUBMIT_FEEDBACK_PREFIX` 与后端 `k1.py` `submit_feedback_message` 文案格式均为前端硬编码精确匹配；**未来后端修改上述文案时，必须同步更新前端常量并同步更新回归测试（如 `tests/issue-11-12-regressions.test.tsx` 与 `workbench-feedback.test.tsx`）**（若未同步，无快照兜底只会退化为安全分类说明，不会导致新答疑冒充反馈，但精确换题原文的识别与沿用会失效）。切换目标、新建目标、离开目标、更换/清除 token（统一经 `beginEpoch()` 将 `previousTaskForFeedback` 置空）时同时清空/重置锁定映射与任务跃迁上下文。`ActivityPanel` 的 `previous-attempt-message` 通过 `previousAttemptFeedbackText` 取值：优先使用锁定快照（因此手动换题通知、新题后续普通 `ask` 答疑回复或 `help` 对 `snap.message` 的改写不再污染卡片正文，而导师区 `tutor-message` 与结果页 `server-message` 仍正常显示实时 `snap.message`）；内存无快照（如刷新后）时，仅当 `snap.message` 仍是上述精确自动换题反馈原文（未被后续新题消息覆盖）才沿用，否则回退为按 `previousProgress.state` 派生的安全结论说明（`previousAttemptFallbackExplanation`，“原答与结论以服务端记录为准”），绝不把换题通知、新题答疑（即使以“上一题”开头）、帮助或过渡消息当作上一题反馈展示。卡片原答（`previousAttempt.text`）、分类标签（`previousProgress.state`）、方向、帮助记录与引用字段保持不变。

### 409 与版本冲突

- `submit`/`help` 等事件遇到 409（`revision_conflict`、`task_version_conflict`、`task_not_current`、`goal_not_active` 等）：
  1. 先只读 `GET` 重读快照；
  2. 不自动重发，保留输入框文本（题目已换时保留在旧 `task_id` 槽位并在冲突条展示原文供复制，**不投到新题**）；
  3. 只有用户点击冲突条中的主按钮才重试。重试会生成**新的 `event_id`**，使用重读后的最新 `expected_learning_revision`、`task_version` 和输入框当前文本。题目已经更换时不提供「提交旧答案到新题」按钮。
- `PUT draft` 遇到 409 `draft_revision_conflict`：
  - 保留本地 `text` 与服务端返回的 `current_text`、`current_draft_revision`，并排展示两份文本；停止该槽位自动保存直到用户处理；
  - 用户显式点「采用服务端草稿」（不发 PUT）或「保留我的文本并基于 vX 保存」（新 `event_id`、`draft_revision = current_draft_revision`）。若再次 409，继续保留双方文本直到用户决策。

### 并发与迟到响应防护

- 所有事件按钮有同步 `busy` 单飞锁（附归属令牌，`finally` 只能释放自己那次锁），切换目标或换 token 时通过 `epoch` 递增清空并中断旧请求（`AbortController`），防止旧请求回调误改新页面或误释放新请求锁。
- 草稿按 `task_id` 建独立 `DraftSlot`：单飞串行写入，保存期间继续输入的文字不会被保存响应覆盖；换题时新题槽位来自新题 `task.draft`（通常为空），绝不复制旧题文本。
- 快照读取带递增 `snapshotSeq` 与 `revision` 单调校验，旧 GET 不覆盖新 GET；运行状态到达终态后忽略非终态的旧轮询结果。

### 401 / 404 / 422 / 503 与无网

- **401**：顶部内联横幅提示 token 失效，提供重新输入 token 的输入框；工作台不卸载、不丢未提交文字；更新 token 后只读重读当前目标快照。若当前无 token（首次或主动清除），显示登录卡片并保留 URL 中的 `goal_id`。
- **404**：区分目标快照读取（提示「不存在或不属于当前身份」，不泄露他人目标是否存在）与单个运行 404（重读快照）。提供「打开已有目标 / 建立新目标」入口。
- **422 / 503**：展示服务端 `detail` 对应说明（含 `kimi_flash_unavailable`），保留输入。
- **无网**：监听 `online`/`offline` 并处理 `fetch` 网络异常。断网时作答与提问输入仍可编辑并写入 `sessionStorage` 未保存草稿；断网点提交/帮助/答疑直接提示「未发出」，不产生假未确认记录。恢复网络后只读拉取快照，不自动重交。

## 布局与无障碍

- 桌面与手机均为单栏，DOM 顺序为活动 → 导师 → 地图（不使用 `order` 重排，键盘 Tab 顺序与视觉一致）。活动卡片始终展开，导师、地图、原答、帮助声明和运行诊断默认按需折叠；展开/收起不会卸载作答表单，也不会丢输入。
- 帮助按钮和已交付帮助集中在活动区的原生 `details` 中，新帮助到达时展开并明确标记“本题已使用帮助”。例行受理状态和版本/运行号收进诊断区，错误、冲突与失败仍直接显示。
- 在 `max-width: 1099px` 或 `pointer: coarse` 下，按钮、下拉框、文本输入与摘要（含“帮助与把握声明”“查看工程状态”“调整目标描述”）均有 48px 最小高度规则（文件末尾媒体查询统一覆盖），`.send` 触控尺寸为 48px；在 `max-width: 640px` 或 `pointer: coarse` 下表单文字规则为 16px（`!important`，覆盖内联字号），`#new-goal-text` 已去除内联小字号；桌面非触屏保持原紧凑尺寸。方向选项整标签可点击。跳转链接 `href="#activity-panel"` 指向 `tabindex="-1"` 容器；动态结果与反馈摘要使用 `role="status"`，提交冲突横幅与草稿冲突对照区 `draft-conflict` 均使用 `role="alert"` 且保留本地与服务端两份文本。离题提示正则去掉裸“训练”关键词（关键词仅保留目标词、概率、损失、大模型），“我想训练马拉松跑步”显示 `role="note"` 提示而 K1 相关原话不误报。

> 开发模式提示：`npm run dev` 下 Vite 的 HMR 客户端在浏览器断网重连时可能自行触发整页刷新（已在 Chrome 实测）。本工作台的未保存文本在 `sessionStorage` 和内存中均有兜底，刷新不会重交卷。`npm run preview` 或静态部署产物无 HMR 客户端，断网不会发生该自动刷新。

## 测试与自检命令

在 `apps/web` 执行：

```bash
npm ci
npm run typecheck
npm test          # 60 项 Vitest + Testing Library 回归（5 个测试文件），使用进程内契约回放替身，不访问外网/模型/DB
npm run build
```

`tests/replayBackend.ts` 按 `domain.py` 复刻关键语义（`event_id` 去重在版本检查之前、草稿独立版本与 `draft_revision_conflict` 载荷、运行 `base_revision` 不一致时 `superseded`、`retryable_run` 条件、普通 `ask` 完成交付 `kind='ask'` 帮助曝光与 `computeHelpState` 帮助状态计算、提交时按任务曝光与 `declared_help` 计算答卷 `help_state`、显式 `intent` 不产生帮助曝光等）。`tests/workbench.test.tsx` 覆盖：

- token 只进 sessionStorage、不进 URL/localStorage、白名单与纯文本防注入、`goal_id` URL 恢复；
- 202 后不编造题面、轮询运行并终态重读；
- 交卷 202 后轮询中刷新不重交不重评分、202 返回前刷新不自动重发；
- 网络异常但服务端已入库时原幂等键确认只记一条原答，409 后显式重试成功才清理对应本地草稿；
- 同题 `independent + teach` 已确认原答不显示为未保存、刷新恢复，交卷在途新输入不被清理；
- 外部推进 `draft_revision` 后干净槽采用服务端新草稿并以新版本保存、本地脏槽保留双文本冲突，版本不变时原答确认态保持且零 PUT；
- 独立完成提示在点击前不发换题请求；同 tick 跨入口爆发与跨排队期重复点击/表单提交共用全周期防重，明确 503 且无活跃运行后可重试，服务端换题后提示消失；
- 换题不带入旧答案、未保存本地草稿刷新恢复；
- 409 草稿冲突保留双文本、用户显式两种处理分支；
- 提交 409 重读快照后由用户显式重试（新 `event_id` + 新版本）；
- 首屏固定范围、默认目标原话及无关输入提示，不发起隐式建目标请求；
- 提交受理后结果替代默认答题表单、原答只读折叠、刷新后结果保持且仅有只读请求；
- 按需展开帮助、辅导后结果与部分达到的显式复核，点击前零 `ask`、点击后恰好一条；
- 手机与桌面可达（DOM 顺序、导师/地图/诊断展开收起、输入不丢且可提交）；
- 401 换 token 保留文本、404 恢复入口、无网输入保留与恢复不重发；
- 切换目标后迟到快照被丢弃；
- `teach`/`help`/`ask`/`pause`/`resume`/`correct`/`retry` 全部接真实契约；
- `tests/issue-regressions.test.tsx`（4 项，核心 #2/#3/#4/#8）覆盖 Replay/Live `pending` 复核推进与结论说明、Replay 复核无帮助污染换新题、四分类复核/换题 `intent` 与复核/巩固标签标题一致性；`tests/replayBackend.ts` 同步模拟了 `ask` 的可选 `intent`、`completeRun` 的 `ask_intent` 与 `purpose`。
- `tests/workbench-touch-entry.test.tsx`（5 项，C 路 #6/#9）覆盖“训练马拉松”离题提示与请求原话不变、K1 相关含训练词不误报、目标输入框无内联小字号、390×844 触屏层叠 48px/16px（含 `change-goal-input`）与 768 触屏平板/1280 桌面非触屏尺寸区分。
- `tests/workbench-feedback.test.tsx`（10 项，B 路 #5/#7/#10）覆盖 `independent`/`review` 自动换题上一题反馈卡默认可见与视口滚入/滚动守卫、刷新保持与新题确认后让位、同题/已更正负向守卫、“见上方原答”文案、草稿冲突 `role="alert"` 与双文本保留及冲突解决行为。
- `tests/issue-11-12-regressions.test.tsx`（12 项，#11 四项 + QA-R1 五项 + #12 三项）覆盖：#11 路径 A 手动 `recheck` 与 `advance` 后卡片正文锁定为上一题反馈（不受换题受理提示与换题通知覆盖、原答/分类/新题空白输入保持）、路径 B 自动换题后普通 `ask` 与 `help` 不改写卡片正文、手动换题+刷新无内存快照及后续答疑后的兜底不回显换题通知/新答疑；QA-R1 五项覆盖①手动换题+重挂载模拟整页刷新+新题普通 `ask`（载荷键仅 `['text']`）回复以“上一题”开头的精确复现、②不刷新对照下新题 `ask`（“上一题”开头）与 `help` 不改写已锁反馈、③刷新后新题帮助/手动换题通知/过渡文案等边界消息即使被置为“上一题”开头也不写入或回显、④自动换题首屏锁定、“上一题”前缀答疑不改写、未穿插消息刷新沿用原文与穿插后刷新回安全说明、⑤`previousAttemptFeedbackText` 纯函数精确文案白名单与优先级；#12 `helpStateLabel` 全分支与未知回退、普通 `ask` 后声明区/导师面板/提交后结果页显示“已记录答疑帮助”且分类为 `assisted`、普通答疑后显式复核新题 `本题暂无已记录帮助` 且上一题卡帮助记录显示上一题自身的“已记录答疑帮助”与“辅导后表现”。
- 显式清除身份的 `swa.*` 缓存/控制器状态清理、无关 `sessionStorage` 保留、迟到响应取消与服务端草稿凭原身份恢复；401 内联换 token 归属验证门闩、跨 token 未归属正文/未确认创建隔离与同人 GET 同目标成功保留本地未保存输入。

## 给 Codex 的独立复验入口与剩余验收项

### 最小复验步骤

1. 按上文启动 PostgreSQL、`LEARNING_MODE=replay` 的 API 与 worker（确认终端未注入真实 `LEARNING_MODE=live`；本机已有 P2 live 环境时不要混用同一开发库跑不确定的在线目标）。用 `learning.user` 创建身份并保存 token。
2. 在 `apps/web` 执行 `npm ci && npm test && npm run build && npm run dev`，浏览器打开 `http://127.0.0.1:5173/`。
3. 建议核查链路：
   - 建目标 → 网络面板确认 `POST /v1/goals` 202 → `GET .../runs/{run_id}` 轮询 → 终态后 `GET .../goals/{goal_id}`；出现首题前无本地假题面。
   - 输入方向与理由 → 保存草稿 200（`draft_revision` 递增）→ 交卷 202 → 在轮询未完成时刷新页面 → Network 与 SQL `learning_attempts` / `learning_assessments` 核对各只有 1 条，且刷新后恢复轮询并在完成后重读快照。
   - 外部用另一终端 `curl`（带同一 Bearer token）对当前草稿 `PUT` 推进一次 `draft_revision` → 前端点「保存草稿」触发真实 409 → 对照两份文本 → 点「保留我的文本并基于 vX 保存」确认成功。
   - 交卷得到原答后点「更正：刚才是猜的」→ 快照生成 `recheck` 任务且 `latest_attempt.corrected` 为 `true`、原答未删改。
   - 让某个运行失败后观察 `retryable_run` 卡片，点「重试失败步骤」恢复。
   - Chrome DevTools 切换 390×844 视口：确认活动在前、导师和地图可展开且输入保留、无横向滚动；切换 Network Offline（建议在 `npm run preview` 下测，避免 HMR 自动刷新干扰）输入后点提交，确认未发出 POST，恢复网络只读刷新快照。

### 2026-12-25 并行修复整合后工程自验记录（核心 #2/#3/#4/#8 + C #6/#9 + B #5/#7/#10）

上一版改版产物（bundle `index-uGWijhpD.js`）在 2026-12-25 的独立 QA 中**未通过**（Issue #1 汇总、子问题 #2–#10）。下方“本次已实测结果”保留为独立 QA 之前的历史记录。本表记录将核心修复与 C 补丁（`/tmp/study-with-ai-touch-entry.patch`）、B 补丁（`/tmp/study-with-ai-feedback-a11y.patch`）整合进主工作区后的工程自验，**不等同独立 QA 通过**：

- `npm run typecheck` 通过；`npm test` **4 个文件 48/48** 通过（29 + 5 + 10 + 4）。
- 后端在全新独立 tmpfs PostgreSQL 18 上运行 `python -B -m unittest discover -s tests -v`：**222/222 通过，0 跳过**（原 216 + 核心意图 6）。
- `npm run build -- --outDir /tmp/swa-issuefix-build/integrated/dist --emptyOutDir` 通过，产物 `index-CYllOOvI.js`、`index-DLj4PMeD.css`；**未替换 `apps/web/dist`**（仍为 `index-uGWijhpD.js`），未触碰或重启 `18742`/`18472`/`15472` 或业主数据库。
- 真实 Chrome 159 + 学习 API + 独立 PostgreSQL + FakeTransport：9/9 场景验证通过（`s9` 警告文案当场读取无超时）、390px 原 5 项控件全部 48px 且全页可见控件无 <48px、草稿保存刷新恢复与双击防重、跨身份 404 隔离、CDP 无障碍树确认 `draft-conflict` 为 `role=alert`/`live=assertive`；`pageerror=0`、非回环请求 0、真实付费模型请求 0（Replay transport 调用 0，Live 替身调用数与 `llm_attempts` 账本行数一致）。证据在仓库外 `/tmp/swa-issuefix-evidence/`（`before/`、`integrated/`、`integrated-extra/` 与 `int-*.log`）。
- 当前改动保留在主工作区未提交、未推送；GitHub Issues #1–#10 由协调者按关闭规则统一处理（**注：此为 16:22 整合时点状态**，后续独立 QA 与 Issue 关闭状态见下两节）。

### 2026-12-25 最终独立 QA 复验结论（Issues #2–#10，整合态）

- 最终独立 QA 报告：`/tmp/swa-qa-final/qa-final-report.md`（QA 进程与临时数据库均已由 QA 清理）。复验对象为三路上述整合后主工作区，前端 Vitest **48/48**、后端独立 tmpfs PG 18 全量 **222/222**（0 跳过）、正式构建 **`index-CYllOOvI.js`（309.19 kB）/ `index-DLj4PMeD.css`（20.25 kB）**（与本节工程自验产物完全一致，确定性同源证明）。
- 真实 Chrome `159.0.8154.113` + 真实学习 API + 独立 PostgreSQL + 纯内存 FakeTransport：**#2、#3、#4、#6、#7、#8、#9、#10 全部通过，#5 原文限定的“自动换题首屏”路径通过**；`ask` 可选 `intent` 的兼容性、幂等、409 守卫与缺省普通 `ask` 帮助/分类语义核验通过；OpenAPI 与 `HEAD` 深度一致；全局非回环请求 0、`pageerror` 0、零真实付费模型调用。
- **Issue 关闭与新发现**：原始 **#2–#10 已在独立 QA 通过后由协调者于 2026-12-25 全部关闭**；`#1` 为发布决策汇总单仍 `OPEN`。QA 另新发现两个 P3：**F-1 → GitHub #11**（上一题反馈卡正文在手动换题/新题后续答疑后被覆盖）与 **F-2 → GitHub #12**（`help_state='ask'` 显示英文 `ask`），并另记录文档口径提示 F-3。（后续状态：#12 与 #11 均已通过独立 QA 复验并由协调者关闭为 `CLOSED`，#2–#12 现已全部 `CLOSED`；#11 的 QA-R1 修复与最终独立复验见下文专节。）本机 `18742` 因 `dist` 未替换仍伺服旧版 `index-uGWijhpD.js`。

### 2026-12-25 Issues #11/#12 修复工程自验记录（编码方：本地 Kimi Code）

> 本节为**首轮编码方工程自验**（历史时点记录，当时 #11、#12 均 `OPEN`）。后续 #12 与 #11（含 QA-R1）均已先后通过独立 QA 复验并由协调者关闭（均为 `CLOSED`）；详见下文 QA-R1 修复节与最终收尾节。

- **运行模型与上下文证据**：Session ID `session_e1d93836-9c94-48cb-a0d1-3ea255004299`；环境变量 `KIMI_MODEL_THINKING_EFFORT=max`、`KIMI_MODEL_MAX_CONTEXT_SIZE=1048576`（1M）；`~/.kimi-code/sessions/wd_study-with-ai_74294ca5d9fb/session_e1d93836-9c94-48cb-a0d1-3ea255004299/logs/kimi-code.log` 中全程唯一 `llm config` 为 `provider=openai model=k3.2-flash modelAlias=kimi-code/k3.2-flash thinkingEffort=max`（截至证据归档 `llm request`/`llm response` 各 49 条，无改档记录）；`agents/main/wire.jsonl` 的 `usage.record` 模型集合仅为 `["kimi-code/k3.2-flash"]`。证据归档 `/tmp/swa-fix-11-12/model-evidence.json`。
- **最小修复文件**：仅改前端 `src/labels.ts`（`helpStateLabel` 增加 `case 'ask': return '已记录答疑帮助'`）、`src/controller.ts`（新增 `attemptFeedbackById` 状态与 `previousAttemptFeedbackText` 纯函数，生命周期随目标/token 清理）、`src/components/ActivityPanel.tsx`（卡片正文改调 `previousAttemptFeedbackText`）；测试改动为新增 `tests/issue-11-12-regressions.test.tsx` 与对齐测试替身 `tests/replayBackend.ts` 的普通 `ask` 帮助暴露/`computeHelpState`（对齐后既有 48 项先行全绿）。后端代码零改动，OpenAPI 与数据库契约不变。
- **测试与构建命令与结果**（`apps/web`）：
  - `npm run typecheck`（`tsc --noEmit`）与 `npx tsc --noEmit --incremental false`：退出码均 **0**（日志 `/tmp/swa-fix-11-12/logs/frontend-typecheck.log`）。
  - `npm test`（`vitest run`）：退出码 **0**，**5 个测试文件、55/55 通过**（29 + 4 + 5 + 10 + 7；日志 `logs/vitest-all.log`）。新增 7 项在修复前 RED 运行 **7/7 失败且全部精确命中缺陷文本**（日志 `logs/red-issue-11-12.log`）。
  - 正式构建（不触碰 `apps/web/dist`）：`npm run build -- --outDir /tmp/swa-fix-11-12/build/formal --emptyOutDir` 退出码 **0**（`tsc --noEmit` + `vite build`），产物 **`assets/index-BH5mMXEz.js`（311.05 kB）** 与 **`assets/index-DLj4PMeD.css`（20.25 kB）**（日志 `logs/build-formal.log`）。整合态历史证据仍为 `index-CYllOOvI.js` / `index-DLj4PMeD.css`，未引用任何更早的整合前草稿数字或哈希。
  - 后端未改代码，按任务规则未重跑后端全量；最终独立 QA 对同一份后端代码的 **222/222** 结论继续有效。
- **真实 Chrome + 学习 API + 独立 PostgreSQL + FakeTransport 工程自验**：
  - 架构与安全：自建 tmpfs PostgreSQL 18 容器（非超级用户 `study_p1_test`），Live 库经 `migrate.run_migrations` 建库；`create_app` + `uvicorn` 提供真实 HTTP API，后台调用 `learning.worker.run_once(..., transport=FakeTransport, env=...)`；`FakeTransport` 纯内存构造 `HttpResponse`，进程内包装 `socket.socket.connect` / `connect_ex` 阻断一切非 `127.0.0.1/localhost/::1` TCP 连接，清除真实供应商密钥与代理变量并使用假密钥；前端用 `vite preview --outDir /tmp/...` 伺服；真实 Google Chrome `159.0.8154.113`（Playwright `channel="chrome"`）启动参数将代理指向 `127.0.0.1:9`，`context.route` 仅放行回环并记录非回环请求与 `pageerror`。
  - **RED 对照（整合前构建 `index-CYllOOvI.js`）**：4/4 业务场景全部按预期失败，精确复现路径 A 卡片正文变为 `已为你换了一道复核题…`、路径 B 自动换题后卡片正文被新答疑回复覆盖、#12 声明区显示 `服务端记录的本题帮助状态：ask`（结果 `/tmp/swa-fix-11-12/e2e/results-prefix-red.json`，截图 `shots/prefix-red_*.png`）。
  - **GREEN 复验（修复后构建 `index-BH5mMXEz.js`）**：全新数据库重跑同一套件，**4/4 业务场景 + 3/3 全局安全核验全部通过**（`e2e/results-fixed-green.json`）：
    1. `i11_path_a_manual_recheck_body_ownership`：路径 A 卡片正文精确等于上一题导师反馈原文（`上一题导师反馈原文：方向判断反了…`），同时 `tutor-message` 为换题通知 `已为你换了一道复核题…`；卡片 `top=15.66, bottom=172.55 < innerHeight=900`、不在任何 `<details>` 内、位于题面前，标签 `部分达到`、原答与 `本题暂无已记录帮助` 保持，手动换题模型调用增量 0、帮助曝光增量 0；刷新后无内存快照时卡片正文回退为分类结论说明且不含换题通知。
    2. `i11_path_b_after_manual_chat_and_i12_labels_and_classification`：手动换题后在新题普通 `ask`（载荷键仅 `['text']`），`tutor-message` 显示新答疑回复而卡片正文仍为 `上一题导师反馈原文：部分达到…`；声明区显示 `服务端记录的本题帮助状态：已记录答疑帮助`、导师面板显示 `（已记录答疑帮助）`、`activity-help` 显示 `答疑`；SQL 确认新增 1 条 `kind='ask', origin='ask', delivery_status='delivered'` 曝光，随后提交 `help_state='ask'`、分类 `assisted`（`辅导后表现`），结果页显示 `帮助记录：已记录答疑帮助`。
    3. `i11_auto_advance_visibility_kept_and_path_b_chat_protection`：自动 `independent` 换 `followup` 首屏卡片默认可见且在视口内（`top=15.66, bottom=217.55`），正文为 `上一题方向与理由核对通过，本次记为独立表现。请继续完成这道新题。`、标签 `独立表现`、原答保留、输入为空；普通 `ask` 后正文不变而导师区显示新回复；刷新（服务端 `message` 已是新答疑）后卡片正文不冒充新答疑、原答与分类保持。
    4. `i12_other_help_labels_explicit_recheck_mobile_390`（390×844 触屏）：普通 `ask` 后标签中文正确；声明 `external_help` 提交后结果页显示 `已声明外部帮助`（分类 `辅导后表现`）；再显式 `recheck` 后新题 `help_state='none'`、曝光与模型调用增量均 0，上一题卡正文保持上一题讲解反馈且帮助记录显示 `已声明外部帮助`，新题显示 `本题暂无已记录帮助`，横向溢出 0px，帮助声明 summary 高 48px。
    5. 全局安全：全部浏览器上下文 **`non_loopback = 0`、`pageerror = 0`**；`llm_attempts` **17** 行（`succeeded=17`，`SUM(total_tokens)=2040 = 120×17`）与 `FakeTransport` **17** 次调用逐笔一致，`socket_guard_blocks=[]`（零真实付费模型调用、零非回环外连尝试）。
  - 清理与保护：自验结束后自建 `vite preview`/后端进程全部停止、临时 PG 容器 `swa-fix11-12-pg-0d4d6b` 已删除（证据 JSON/截图/日志保留在 `/tmp/swa-fix-11-12/`）；`apps/web/dist` 三个文件 SHA-256 未变，`18742`/`18472`/`15472` 监听 PID 仍为 `72909`/`24404`/`61197`，业主数据库容器未访问，`git diff --check` 退出码 0，`HEAD` 仍为 `76c2d3d`。

### 2026-12-25 独立 QA 复验后：#12 关闭与 #11 QA-R1 残留边界修复（编码方：本地 Kimi Code）

> 本节记录首轮独立 QA 复验后的 QA-R1 修复与**编码方工程自验**（历史时点记录，当时 #12 为 `CLOSED`、#11 为 `OPEN`）。后续 #11 已通过最终独立 QA 复验并由协调者关闭为 `CLOSED`（见下一节最终收尾记录）。

- **独立 QA 首轮复验结论**（报告 `/tmp/swa-qa-reverify-11-12/qa-reverify-report.md` §4.4）：#12 五处中文标签、SQL 曝光、分类与显式 intent 全部通过并已关闭；#11 原路径 A/B、#5 自动换题首屏、原答、分类通过，但手动换题并整页刷新后内存 `attemptFeedbackById` 清空，此时在新题普通 `ask` 若导师回复以“上一题”开头（如 `上一题讲的是…`），会被当作自动换题反馈锁进上一题卡正文（QA-R1，P3）。
- **根因（两处同源）**：
  1. `src/controller.ts` 的 `applySnapshot` `else if` 分支在 `latest_attempt` 属于先前任务且内存无该 `attempt_id` 键时，不要求本会话内发生过“该 `attempt` 所属任务 → 新任务”的切换跃迁，仅凭 `isAutoSwitchFeedbackMessage(snap.message)` 即锁定。
  2. `isAutoSwitchFeedbackMessage` 原仅按裸前缀 `startsWith('上一题')`（或 `（回放评分替身`）判断；同时 `previousAttemptFeedbackText` 在内存无锁定值时也用该函数直接回显 `snap.message`。因此即使只修 `applySnapshot`，新题答疑回复仍可能从纯函数兜底进入卡片正文。
- **本轮修改文件与修复内容**（仅前端 1 个生产文件 + 1 个测试文件，后端零改动）：
  - `src/controller.ts`：① `isAutoSwitchFeedbackMessage` 收窄为 `LIVE_AUTO_SWITCH_FEEDBACK_MESSAGES`（后端 `live_runtime.py` `_safe_submit_message` 的 5 句精确文案，全后端仅在提交 `assess` 自动换题原子提交时写入）或回放提交反馈精确前缀 `（回放评分替身，非真实模型评分，不授予掌握）程序核对`，且非过渡消息；② `applySnapshot` 补锁分支新增 `previousTaskForFeedback`（上一已应用快照的任务 `goalId/id/version`）必须等于 `latest_attempt` 的任务与目标的条件，确保只有本会话内实际观察到从该 attempt 所属任务切出的跃迁才补锁；`previousTaskForFeedback` 在 `beginEpoch()` 统一置空（覆盖 `openGoal`/`leaveGoal`/`clearToken`/`setToken`/`executeCreateGoal` 等所有 epoch 重置），初始加载/整页刷新首份快照不会补锁；③ `previousAttemptFeedbackText` 逻辑保持“锁定快照优先 → 精确自动换题反馈原文兜底 → `previousAttemptFallbackExplanation` 分类安全说明”，因 `isAutoSwitchFeedbackMessage` 收窄而不再回显任意“上一题”前缀消息。`ActivityPanel.tsx`、`labels.ts`、`replayBackend.ts` 本轮未改。
  - `tests/issue-11-12-regressions.test.tsx`：新增 `Issue #11 QA-R1 反馈锁定收窄回归` describe 共 **5 项**（精确复现 QA-R1、不刷新+帮助对照、帮助与过渡消息边界、自动换题首屏与两种刷新顺序边界、`previousAttemptFeedbackText` 纯函数白名单），该文件由 7 项增至 **12 项**。
- **模型/思考强度/上下文证据**：Session `session_cbf3aa28-b35d-4337-b646-5a87883128f0`（Bash 父进程链 `kimi-code` PID `98303`），`KIMI_MODEL_THINKING_EFFORT=max`、`KIMI_MODEL_MAX_CONTEXT_SIZE=1048576`（1M）；`logs/kimi-code.log` 全程唯一 `llm config` 为 `model=k3.2-flash modelAlias=kimi-code/k3.2-flash thinkingEffort=max`；截至终检抽样 `llm request`/`llm response` 各 53 条，`wire.jsonl` 53 条 `usage.record` 全部 `kimi-code/k3.2-flash`、52 个 `step.end` 全部 `k3.2-flash`、53 个真实 `think` 思考块（`wire_profile_bind` 的 `high` 为 `config.toml` 全局初始快照，早于环境变量覆盖生效，与 QA 报告 §1 口径一致）。归档 `/tmp/swa-qa-r1-fix-11/model-evidence.json`。本 worker 即 Orca 直接以指定模型/强度启动的 Kimi Code 会话，亲自执行，未派生子代理。
- **Vitest 与类型检查、正式构建（`apps/web`）**：
  - RED（仅写测试未改生产代码时运行 `npx vitest run tests/issue-11-12-regressions.test.tsx`）：**12 项中 4 项失败、8 项通过**——失败的 4 项全部精确失败在目标断言（卡片正文变成了 `上一题讲的是目标词概率与负对数的关系…` 或 `上一题相关的提示…`），不刷新对照与原有 7 项全部通过（日志 `/tmp/swa-qa-r1-fix-11/logs/vitest-issue11-red.log`）。
  - GREEN：`npm run typecheck` 与 `npx tsc --noEmit --incremental false` 退出码 **0**；`npm test` **5 文件 60/60 通过**（29 + 4 + 5 + 10 + 12，日志 `logs/typecheck-1.log`、`logs/tsc-noincr.log`、`logs/vitest-all-1.log`）。原 4 个测试文件与 QA 快照一致未改。另在临时复制运行（跑后即删，未留仓库文件）独立 QA 自带探针 `/tmp/swa-qa-reverify-11-12/qa-boundary-probe.test.tsx`，P1（不刷新）与 P2（手动换题+刷新+“上一题”前缀回复）**2/2 通过**（`logs/vitest-qa-probe.log`）。
  - 正式构建到 `/tmp`（未碰 `apps/web/dist`）：`npm run build -- --outDir /tmp/swa-qa-r1-fix-11/build/formal --emptyOutDir` 退出码 0，产物 **`assets/index-ox7HoIwc.js`**（311.89 kB，311,895 B，SHA-256 `f9fe2c1a6f958c275680f29e762d36bf961131ebe80759b56f318e4566b5fc64`）与 `assets/index-DLj4PMeD.css`（SHA-256 `2e279d4b25569ce5423716a2fabc76f49fab6abfa39346d9579f7cd93abc553b`）。`apps/web/dist` 三文件 SHA-256 前后不变（`index-uGWijhpD.js` 等哈希核对 OK）。
  - 后端未改：43 个 `apps/learning` 源码/测试/SQL/toml 文件 SHA-256 前后 100% 一致，按规则引用既有后端全量 **222/222**（独立 QA 亦已核对）结论，未重复跑后端 unittest；浏览器复验跑的是真实 Live 后端代码路径。
- **真实 Chrome 159 + Live 学习 API + 独立 PostgreSQL + FakeTransport 定向复验**（脚本与证据均在 `/tmp/swa-qa-r1-fix-11/`）：
  - 栈与安全：自建 tmpfs `postgres:18-alpine` 容器 `swa-qa-r1fix-pg-c1a84a`（随机回环端口 `53580` 非 `15472`，`study_p1_test` 角色 `f|f|f` 非超级用户），每轮 `migrate.run_migrations` 新建独立数据库；`create_app` + `uvicorn` + 后台 `worker.run_once(transport=FakeTransport)`（纯内存 `HttpResponse`、`total_tokens=120`，进程内 socket 守卫拦截非回环连接并清除真实 `*_API_KEY`/代理变量）；`vite preview` 伺服 `/tmp` 构建目录仅代理 `/v1` 到自建 API；真实 Chrome `channel="chrome"` 版本 **`159.0.8154.113`**，代理指向死端口 `127.0.0.1:9` + `context.route` 非回环拦截。
  - **同一脚本同断言 RED→GREEN**：`e2e/qa_r1_browser.py` SHA-256 `0ec03aac5e8e377764f14f40f7d644ae19dd3758ce2083cc29156b214dbaf643`。
    - RED（在 `/tmp` 独立副本中仅还原本轮 `controller.ts` 改动的修复前构建 **`index-BH5mMXEz.js`**，SHA-256 `e87f5d8b…` 与 QA 复现 QA-R1 的构建逐字节一致；全新库 `swa_qar1_red_ev_test`）：退出码符合预期（`EXPECT_PASS=0`），`results-red_ev.json` 记录 **2 过 2 失败 + 安全全过**——`qa_r1_manual_switch_reload_ask_prefix_prev` 失败且 `reproduced_new_ask_locked_as_prev_feedback: true`（刷新后卡片先从 `PRIOR_A` 变为安全说明，新题 ask 后正文变为新答疑 `ASK_REPLY_STARTS_PREV`）；`auto_switch_first_screen_and_reload_boundaries` 在旧版初始加载也补锁旧 `INDEP_MESSAGE` 的差异断言上失败；不刷新对照与显式 `advance` 非前缀场景通过。RED 卡片截图 `shots/red_ev_s1_card_after_reload_ask.png` 已目视确认正文为新答疑。
    - GREEN（修复后构建 **`index-ox7HoIwc.js`**；全新库 `swa_qar1_green_ev_test`）：**退出码 0，`results-green_ev.json` 记录 4/4 场景通过、`all_pass: true`、`safety_all_pass: true`**：
      1. `qa_r1_manual_switch_reload_ask_prefix_prev`：手动 `recheck` 后卡片正文 `PRIOR_A`（换题模型/曝光增量 0，`intent='recheck'`）；真实 `page.reload()` 后卡片正文为 `PARTIAL_FALLBACK`（`上一题结果记为部分达到…原答与结论以服务端记录为准。`）；新题普通 ask（POST payload 键精确 `['text']`）回复 `上一题讲的是…本题换了初始概率…` 后，`tutor-message` 为新答疑，而卡片正文仍精确等于 `PARTIAL_FALLBACK`（`reproduced_new_ask_locked_as_prev_feedback: false`），`部分达到`、原答、DB `classification=['partial']` 保持，声明区 `已记录答疑帮助`。卡片截图 `shots/green_ev_s1_card_after_reload_ask.png` 与全页截图 `shots/green_ev_s1_after_reload_ask_full.png` 已目视核对。
      2. `control_manual_switch_no_reload_ask_and_help_prefix`：不刷新对照下，新题“上一题”前缀 `ask` 与随后 `看提示` 均不改写卡片正文的 `PRIOR_A`。
      3. `auto_switch_first_screen_and_reload_boundaries`：自动换 `followup` 首屏（先滚到 `scrollY=786` 底部）自动滚入视口（`top=16.16, bottom=218.05 < innerHeight=800`，不在 `<details>` 内、在题面前），正文 `INDEP_MESSAGE`、标签 `独立表现`、原答保留、输入为空；未穿插消息即刷新仍为 `INDEP_MESSAGE`；刷新后再做“上一题”前缀 ask 回安全说明 `INDEP_FALLBACK`（不回显新答疑）；另起干净目标自动换题后会话内不刷新 ask 正文保持 `INDEP_MESSAGE`，再刷新回 `INDEP_FALLBACK`。
      4. `explicit_advance_intent_and_non_prefix_reply`：显式 `intent='advance'`（UI 点击 `继续：换一道 K1 题`）进入 `followup` 新题、`help_state='none'`，**transport 模型调用增量 0、曝光增量 0**；卡片保持上一题 `PRIOR_INDEP` 与非前缀答疑隔离，刷新后回 `INDEP_FALLBACK`。
    - 全局安全（RED 与 GREEN 均通过）：`non_loopback=0`、`pageerror=0`、`console_errors=0`；GREEN 中 `FakeTransport` **20** 次调用与 `llm_attempts` **20** 行一一对应（全部 `succeeded`，`SUM(total_tokens)=2400=120×20`，provider 与 model 各仅 1 种），`socket_guard_blocks=[]`（**零真实付费模型**）。
  - 清理与保护：自建全部后端/`vite preview` 进程已停止（临时端口 `lsof` 无监听），临时 PG 容器 `swa-qa-r1fix-pg-c1a84a` 已删除；`18742`/`18472`/`15472` 监听 PID（`72909`/`24404`/`61197`）与业主 worker（`24400`）启动时间前后完全一致，业主数据库未连接。`18742` 仍伺服旧版 `index-uGWijhpD.js`。

### 2026-12-26 #11 最终独立 QA 复验通过与收尾状态（#2–#12 全部 CLOSED，提交/发布待决策）

> 本节为文档收尾记录，**只改文档，未改任何生产代码或测试**。本轮用 `gh issue` 只读核对 GitHub 实际状态：**#11 为 `CLOSED`**（由协调者在最终独立 QA 通过后关闭）、**#12 为 `CLOSED`**，**#2–#12 现已全部 `CLOSED`**；当前唯一 `OPEN` 的 Issue 是 **`#1`**（`[QA] 工作台分阶段改版独立验收缺陷汇总`）。本收尾未 commit/push、未建 PR、未评论或关闭任何 Issue、未修改或重启业主服务。

- **最终独立 QA 复验报告**：`/tmp/swa-qa-r1-reverify/qa-r1-reverify-report.md`（独立 QA worker `task_afc03ca8a61d` 亲自执行）。结论：#11（含 QA-R1 残留边界）通过全部独立复验，QA 建议可关闭，协调者已据此关闭 #11。
- **最终独立 QA 验证结果（QA 独立实测数据）**：
  - **Vitest 与静态检查**：`npm test` **5 文件 60/60 通过**（`workbench.test.tsx` 29、`issue-regressions.test.tsx` 4、`workbench-touch-entry.test.tsx` 5、`workbench-feedback.test.tsx` 10、`issue-11-12-regressions.test.tsx` **12**），原 48 项测试文件 SHA-256 逐字节未变（4/4 MATCH）；`npm run typecheck` 与 `npx tsc --noEmit --incremental false` 退出码均 `0`。QA 在 `/tmp` 副本独立重跑 RED（替换为哈希校验过的修复前 `controller.ts`，SHA `35fc2756…`）得到 **4 failed / 8 passed**，4 项失败全部为新增 QA-R1 用例且精确失败于目标断言（日志 `logs/vitest-red-r1.log`）；上一轮 P1/P2 探针在当前代码 **2/2 通过**。
  - **正式构建**：QA 独立构建到 `/tmp` 产出 **`index-ox7HoIwc.js`**（311,895 B，SHA-256 `f9fe2c1a6f958c275680f29e762d36bf961131ebe80759b56f318e4566b5fc64`）与 **`index-DLj4PMeD.css`**（SHA-256 `2e279d4b…`），与编码方工程自验产物逐字节一致；后端 43 个文件 SHA-256 零差异，沿用后端 **222/222** 结论。
  - **真实 Chrome 全场景通过**：真实 Google Chrome `159.0.8154.113`（死代理参数 + `context.route` 非回环白名单 + `service_workers="block"`）+ `create_app` 真实 Live API/worker + 自建独立 tmpfs PostgreSQL 18（容器 `swa-qa-r1rev-pg-b7bdb6`、随机回环端口 `63298` 非 `15472`、`study_p1_test` 角色 `f|f|f`）+ 纯内存 `FakeTransport`。GREEN 在全新干净库 `swa_qa_r1rev_green_test` 上 **4/4 主场景 + 补充跃迁探针 + 安全核验全部 `pass: true`，`all_pass: true`，套件退出码 `0`**（`/tmp/swa-qa-r1-reverify/results-green.json`、`logs/chrome-green.log`）：
    1. `qa_r1_manual_switch_reload_ask_prev_prefix`（QA-R1 核心与扩展）：手动换题 + `reload()` 后卡片为 `PARTIAL_FALLBACK`；连续 3 次普通 `ask`（载荷键仅 `['text']`，第 1、2 次回复以“上一题”开头，第 3 次非前缀）及再次 `reload()` 后卡片正文**全部保持 `PARTIAL_FALLBACK`**，`tutor-message` 正常显示各次新答疑；卡片仍显示上一题 `本题暂无已记录帮助`（与当前新题 `已记录答疑帮助` 区分正确），DB `classification=['partial']`、attempt 数 `1`。
    2. `p1_no_reload_lock_and_explicit_intent`（不刷新锁定 + 多跳显式换题）：不刷新时 `ASK_PREV_1` 前缀答疑不改写 `PRIOR_A`；已有 `ask` 曝光任务上显式 `intent='advance'` 后新题 `followup`/`help_state='none'`、**模型调用增量 0、曝光增量 0**，多跳后上一题卡仍保持 `PRIOR_A`。
    3. `auto_switch_first_screen_scroll_chat_and_cold_reload`：1280×800 滚到底部（`scrollY=786`）自动换 `followup` 后卡片自动滚入视口（`top=16.16, bottom=218.05 < 800`），正文 `INDEP_MESSAGE`、标签 `独立表现`、原答保留、输入为空；新题“上一题”前缀答疑后保持 `INDEP_MESSAGE`，再刷新（冷加载）变为安全说明 `INDEP_FALLBACK` 且不含新答疑，再发前缀答疑仍保持 `INDEP_FALLBACK`。
    4. `i12_labels_and_ui_explicit_recheck_spotcheck`：#12 声明区、导师面板、结果页 `已记录答疑帮助` 无回归；UI 点击 `继续：做一道复核题`（`intent='recheck'`）模型与曝光增量均 `0`，卡片保持 `PRIOR_A`。
    5. 补充探针 `extra_probes.transition_boundaries_cold_load_and_reload_during_pending_submit`：① 自动换题后未穿插消息直接刷新（冷加载 `prevTask=null`）显示 `INDEP_MESSAGE`，随后前缀答疑改为 `INDEP_FALLBACK` 不回显；② 提交在途（worker 暂停）时整页刷新后恢复 worker 完成自动换题，前端在本会话内观察到合法任务跃迁并正确锁定 `INDEP_MESSAGE`、后续前缀答疑不改写。
  - **安全与账本（GREEN 最终干净轮）**：**非回环请求 `0`、`pageerror` `0`**（另浏览器 console error `0`）；**`FakeTransport` 收到 27 次调用，`llm_attempts` 共 27 行（逐笔一致）**，`succeeded=27`、`SUM(total_tokens)=3240 = 120×27`、`provider` 全为 `deepseek`、`request_model` 全为 `deepseek-flash`，`ledger_match: true`，socket 守卫拦截非回环外连 `0`（**0 真实付费模型**）。RED 对照（修复 QA-R1 前 `index-BH5mMXEz.js`，`results-red.json`）亦安全全过（FakeTransport `24` 次 = `llm_attempts` `24` 行），并精确复现 QA-R1 与自动换题答疑后刷新的旧回显。QA 截图 `shots/green_qa_r1_after_ask1_card.png` 等均已由 QA 目视核对。
- **维护提示（保留 QA 报告 §6.5）**：前端 `src/controller.ts` 中的 `LIVE_AUTO_SWITCH_FEEDBACK_MESSAGES`（5 句精确文案）与 `REPLAY_SUBMIT_FEEDBACK_PREFIX` 为硬编码精确匹配，分别与后端 `live_runtime.py` `_safe_submit_message` 文案和 `k1.py` `submit_feedback_message` 格式耦合。**未来后端修改上述文案时，需同步更新前端常量并同步更新回归测试**；若未同步，无快照回退表现仅为安全分类说明，不会导致新答疑冒充上一题反馈，但精确换题反馈原文的识别与沿用会退化为分类兜底说明。
- **遗留边界说明与下一步（提交/发布待决策）**：
  - 无可靠内存快照且服务端 `goal.message` 已被新题消息覆盖时，卡片正文按设计显示 `previousAttemptFallbackExplanation` 分类安全说明而非上一题导师逐字原文（QA §6.3 确认符合 #11 原文要求，非缺陷）。
  - 本机 **`18742` 仍伺服旧版 `index-uGWijhpD.js`**：`apps/web/dist` 未替换（SHA-256 未变）、`18742` 未重启；本次真实 Chrome 验收的是 `/tmp` 下的 `index-ox7HoIwc.js`。**关闭 #11 不等于本机或线上已发布新版**。
  - 全部代码、测试与文档改动仍保留在工作区**未提交、未推送**（`HEAD` 与 `origin/main` 均为 `76c2d3d`）。**下一步为提交/发布待决策**：由协调者与业主决定是否提交并推送工作区改动、是否替换 `apps/web/dist` 并发布到 `18742`（及发布后冒烟核对）、以及如何处理仍 `OPEN` 的 `#1` 汇总单。

### 本次已实测结果（修复前旧版本历史记录，保留备查）

- 本轮 `npm run build`（`tsc --noEmit` + Vite）通过，生产 bundle 为 `index-uGWijhpD.js`；单元/组件回归当前 `npm test -- --no-cache --no-fsModuleCache --configLoader native` 为 **29/29** 通过（下方真实浏览器联调记录包含初次交付 16 项版本实测）。
- 最终产物在真实 Chrome + 学习 API + 独立 PostgreSQL + FakeTransport 下完成 **15/15** 浏览器检查：桌面独立评估与手动换题、求助后辅导结果与显式复核、390px 手机部分达到与复核、结果和新输入刷新恢复、历史记录默认折叠、48px 触达及零横向溢出。三份答卷/评估为 `independent`、`assisted`、`partial`；10 次替身调用与账本一致，外部请求和页面脚本错误均为 0。证据：`/tmp/study-p3-workbench-redesign/browser-results.json` 及同目录截图。
- 在隔离临时 PostgreSQL 18 容器（tmpfs）+ 真实 FastAPI + 真实 replay `learning.worker` 上完成 Chrome 实测：建目标出题、草稿保存 200 与真实 409 双文本保留/重试保存、交卷轮询终态重读、刷新仅 1 次只读 GET 且 SQL `attempts=1 / assessments=1 / submit_events=1`、更正产生复核题且 `corrected=true`、暂停与继续恢复、注入失败运行后 `retryable_run` → `retry` → 成功重跑且 `attempts` 不增、第二身份读目标与运行均 404、生产构建 390×844 手机布局与 44px 按钮、CDP Offline 下输入保留且不发送 POST、恢复在线自动只读刷新且不自动重交。临时容器、进程与临时凭据文件均已清理，未触碰既有数据库容器和数据卷。

### 未验证与剩余验收项（留给 Codex / P4）

1. **`live` 在线模式浏览器联调**：独立 QA 已于 2026-12-24 用受控临时库和 3 笔预算完成 DeepSeek Flash 浏览器链路，观察到真实独立评估及 `independent + teach` 保留原题的讲解分支；本次前端修正只执行离线契约回归与隔离离线模型替身浏览器验证，不新增真实供应商调用。Kimi Flash 未开放时的浏览器 503 展示、`assess` 自动下发 followup 的线上分支及本次修正后的在线复验仍由后续独立 QA 在明确预算下验收。
2. **浏览器内跨身份 404 负例**：已在真实 HTTP 层验证第二身份读取他人目标与运行返回 404，并在 Vitest 测过 404 界面恢复；Codex 可再用两个浏览器标签（不同 sessionStorage）交叉输入对方 `goal_id` 复核界面表现。
3. **L07 复杂多进程交错与长期超时演练**：前端已防自动重发并遵循版本校验，但多设备同时在线编辑、worker 租约接管叠加人工断网的系统级验收属于 P4，建议结合后端集成测试与录屏完成。
4. **部署与安全响应头**：不在本轮范围。生产静态部署时建议配置 CSP、`Referrer-Policy: no-referrer` 等响应头（前端未用内联脚本，具备收紧 `script-src 'self'` 的条件；当前未在 HTML 写死 CSP meta 以免阻断 Vite dev 的 React Refresh 内联预热脚本）。
