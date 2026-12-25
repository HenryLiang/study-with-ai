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
- `ask`：有当前活动时携带 `task_id`、`task_version` + `{ text }`；服务端返回的讲解通过快照 `message` 和 `current_task.helps`（`delivered` / `unknown`）呈现，前端不编造回复。提问在独立检验中可能计入帮助暴露，界面已明确提示。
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
- 当前题出现已确认 `latest_attempt` 后，结果页替代默认答题表单，先显示已交卷、所选方向、理由保存状态、帮助记录、服务端结果和唯一下一步；题面与理由原文进入只读折叠记录。交卷后有新输入时结果仍留在上方，编辑区自动展开且原文与本地草稿均不丢失。导师 `assess` 分支可由后端自动安排后续题；`teach` 分支保留当前题并展示讲解。独立表现对应“继续：换一道 K1 题”，辅导后表现和部分达到对应“继续：做一道复核题”，只有用户点击才发送 `ask`。页面加载、结果展示和轮询不会自动发出这次请求；按钮沿用 `event:ask` 单飞锁与服务端活跃 `ask` 防重，202 受理后的 `received` / `running` 全周期禁用，运行到达终态并重读后才释放。明确失败且没有活跃 `ask` 时仍可显式重试，失败输入继续保留。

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
- 触屏与小屏控件最小高度 48px，手机表单文字至少 16px；方向选项整标签可点击、不套列表标签。跳转链接 `href="#activity-panel"` 指向 `tabindex="-1"` 容器；动态结果与冲突分别使用 `role="status"` / `role="alert"`。

> 开发模式提示：`npm run dev` 下 Vite 的 HMR 客户端在浏览器断网重连时可能自行触发整页刷新（已在 Chrome 实测）。本工作台的未保存文本在 `sessionStorage` 和内存中均有兜底，刷新不会重交卷。`npm run preview` 或静态部署产物无 HMR 客户端，断网不会发生该自动刷新。

## 测试与自检命令

在 `apps/web` 执行：

```bash
npm ci
npm run typecheck
npm test          # 29 项 Vitest + Testing Library 回归，使用进程内契约回放替身，不访问外网/模型/DB
npm run build
```

`tests/replayBackend.ts` 按 `domain.py` 复刻关键语义（`event_id` 去重在版本检查之前、草稿独立版本与 `draft_revision_conflict` 载荷、运行 `base_revision` 不一致时 `superseded`、`retryable_run` 条件等）。`tests/workbench.test.tsx` 覆盖：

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

### 本次已实测结果

- 本轮 `npm run build`（`tsc --noEmit` + Vite）通过，生产 bundle 为 `index-uGWijhpD.js`；单元/组件回归当前 `npm test -- --no-cache --no-fsModuleCache --configLoader native` 为 **29/29** 通过（下方真实浏览器联调记录包含初次交付 16 项版本实测）。
- 最终产物在真实 Chrome + 学习 API + 独立 PostgreSQL + FakeTransport 下完成 **15/15** 浏览器检查：桌面独立评估与手动换题、求助后辅导结果与显式复核、390px 手机部分达到与复核、结果和新输入刷新恢复、历史记录默认折叠、48px 触达及零横向溢出。三份答卷/评估为 `independent`、`assisted`、`partial`；10 次替身调用与账本一致，外部请求和页面脚本错误均为 0。证据：`/tmp/study-p3-workbench-redesign/browser-results.json` 及同目录截图。
- 在隔离临时 PostgreSQL 18 容器（tmpfs）+ 真实 FastAPI + 真实 replay `learning.worker` 上完成 Chrome 实测：建目标出题、草稿保存 200 与真实 409 双文本保留/重试保存、交卷轮询终态重读、刷新仅 1 次只读 GET 且 SQL `attempts=1 / assessments=1 / submit_events=1`、更正产生复核题且 `corrected=true`、暂停与继续恢复、注入失败运行后 `retryable_run` → `retry` → 成功重跑且 `attempts` 不增、第二身份读目标与运行均 404、生产构建 390×844 手机布局与 44px 按钮、CDP Offline 下输入保留且不发送 POST、恢复在线自动只读刷新且不自动重交。临时容器、进程与临时凭据文件均已清理，未触碰既有数据库容器和数据卷。

### 未验证与剩余验收项（留给 Codex / P4）

1. **`live` 在线模式浏览器联调**：独立 QA 已于 2026-12-24 用受控临时库和 3 笔预算完成 DeepSeek Flash 浏览器链路，观察到真实独立评估及 `independent + teach` 保留原题的讲解分支；本次前端修正只执行离线契约回归与隔离离线模型替身浏览器验证，不新增真实供应商调用。Kimi Flash 未开放时的浏览器 503 展示、`assess` 自动下发 followup 的线上分支及本次修正后的在线复验仍由后续独立 QA 在明确预算下验收。
2. **浏览器内跨身份 404 负例**：已在真实 HTTP 层验证第二身份读取他人目标与运行返回 404，并在 Vitest 测过 404 界面恢复；Codex 可再用两个浏览器标签（不同 sessionStorage）交叉输入对方 `goal_id` 复核界面表现。
3. **L07 复杂多进程交错与长期超时演练**：前端已防自动重发并遵循版本校验，但多设备同时在线编辑、worker 租约接管叠加人工断网的系统级验收属于 P4，建议结合后端集成测试与录屏完成。
4. **部署与安全响应头**：不在本轮范围。生产静态部署时建议配置 CSP、`Referrer-Policy: no-referrer` 等响应头（前端未用内联脚本，具备收紧 `script-src 'self'` 的条件；当前未在 HTML 写死 CSP meta 以免阻断 Vite dev 的 React Refresh 内联预热脚本）。
