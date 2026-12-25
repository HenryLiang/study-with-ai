# Study with AI · 创业项目总览

## 项目进度 · 2026 年 12 月 25 日

**当前交付基线已推送 `origin/main`。** 原基线提交 `76c2d3d4753bdb5a0ce25ff7b298e446949f144b`（首行信息 `Add K1 learning workbench, live model runtime, and project docs`）与本轮工作台修复提交 `b8cb774965c2bec7ecfa299cfedffabeda6d427c`（首行信息 `Fix workbench QA issues #2-#12, feedback attribution, and help labels`，22 个文件：16 修改 + 6 新增，`+3388/-100`）均已普通推送（`git push origin main`，无强推）到 `origin`（`git@github.com:HenryLiang/study-with-ai.git`）的 `main`：修复推送输出 `76c2d3d..b8cb774  main -> main`、退出码 `0`，推送后本地 `HEAD`、`origin/main`、`@{u}`、`git ls-remote` 远端 `main` 与 GitHub API 提交/分支 SHA 全部为 `b8cb774965c2bec7ecfa299cfedffabeda6d427c`（GitHub `PUBLIC` 仓库可见）；其后另跟一个仅改 `README.md` 与 `docs/engineering/first-loop/delivery.md` 的独立文档提交记录本证据并同样普通推送。临时 QA 截图 `output/playwright/p3-desktop.png`、`p3-mobile.png` 继续排除、保留本地未跟踪。敏感扫描仅命中测试假密钥与测试 token（`sk-test-FAKE-WBREV-DS-KEY`、`test-only-token-alice`），无真实凭据、日志、本机运行状态或临时证据入库。

**本轮工作台改版进度与 Issue 修复整合状态**：上一轮改版独立 QA 首轮**未通过**（GitHub Issue #1 汇总，子问题 #2–#10；下文早期“P3 易用性改版工程自验”指独立 QA 之前的旧自验记录）。三路修复整合后，最终独立 QA（报告 `/tmp/swa-qa-final/qa-final-report.md`）在整合态（前端 **48/48**、后端 **222/222**、正式构建 `index-CYllOOvI.js` / `index-DLj4PMeD.css`）以真实 Chrome `159.0.8154.113` + 独立 PostgreSQL + FakeTransport 确认 **#2–#10 原复现与验收路径全部通过**（#5 按原文限定的“自动换题首屏”路径通过），`ask` 新增可选 `intent` 向后兼容、OpenAPI 与 `HEAD` 深度一致。**原始 #2–#10 已在独立 QA 通过后由协调者全部关闭（2026-12-25）**；`#1` 发布汇总单仍 `OPEN`。

最终独立 QA 另新发现两个 P3 边界问题并单独建单跟踪：**#11**（QA 编号 F-1，“上一题结果与反馈”卡正文被换题通知或新题答疑覆盖）与 **#12**（QA 编号 F-2，`help_state='ask'` 在界面显示英文 `ask`）；二者为当时 QA **新发现 Issue**，不是原 #2–#10 验收失败。#12 已在首轮修复后通过独立 QA 复验并由协调者关闭；#11 首轮独立 QA 复验原路径通过但发现残留边界 **QA-R1**（手动换题 + 整页刷新 + 新题普通 `ask` 回复以“上一题”开头），经本地 Kimi Code 收窄修复后，**#11（含 QA-R1）已通过最终独立 QA 快速复验（报告 `/tmp/swa-qa-r1-reverify/qa-r1-reverify-report.md`），并由协调者在 GitHub 关闭**。

#11 最终独立 QA 复验结果（独立 QA 实测，非编码方自报）：Vitest **5 文件 60/60 通过**（`issue-11-12-regressions.test.tsx` 12 项含 QA-R1 五项，原 48 项逐字节未变，独立 RED 为 4 项失败全部命中目标断言），类型检查与非增量 `tsc` 均退出码 0；正式构建 `index-ox7HoIwc.js` / `index-DLj4PMeD.css`（输出至 `/tmp`）与工程自验产物哈希一致；真实 Chrome `159.0.8154.113` + Live 学习 API + 独立 PostgreSQL + FakeTransport 下 **4/4 主场景 + 补充跃迁探针 + 安全核验全部通过（`all_pass: true`）**；`FakeTransport` **27 次调用与 `llm_attempts` 27 行账本完全一致**（`succeeded=27`、`SUM(total_tokens)=3240=120×27`、`ledger_match: true`），**0 非回环请求、0 `pageerror`（另 0 console error）、0 真实付费模型**（后端 43 文件哈希未变，沿用 222/222）。详细证据与逐 Issue 记录见[交付清单](docs/engineering/first-loop/delivery.md)。

本轮已用 `gh issue` 只读核对 GitHub 实际状态：**#11、#12 均为 `CLOSED`，#2–#12 现已全部 `CLOSED`**；当前唯一 `OPEN` 的 Issue 是 **`#1` 发布决策/独立验收汇总单**。修复代码、测试与相关文档已全部包含在修复提交 `b8cb774965c2bec7ecfa299cfedffabeda6d427c` 及随后的独立文档提交中并推送到 `origin/main`（工作区仅剩两张明确排除的旧 QA 截图未跟踪）。`apps/web/dist` 未替换，`18742` 仍伺服旧版 `index-uGWijhpD.js`（代码推送与关闭 Issue 均不等于 `18742` 已发布新版）。提交与推送环节未建 PR、未评论或关闭任何 Issue、未改动业主服务或业主数据库。

维护提示（独立 QA 报告 §6.5）：前端 `LIVE_AUTO_SWITCH_FEEDBACK_MESSAGES` 5 句精确文案集合与后端 `live_runtime.py` `_safe_submit_message` 硬编码精确耦合（回放 `REPLAY_SUBMIT_FEEDBACK_PREFIX` 亦与 `k1.submit_feedback_message` 格式耦合）；**未来后端调整上述文案时，必须同步更新前端常量并同步更新回归测试**。

|Issue|负责来源|完成内容与修复要点|验证证据|遗留问题与下一步|
|---|---|---|---|---|
|#2 [P1] Replay 待核无法继续|核心|待核主操作改为可推进“继续：做一道复核题”并说明回放待核边界|整合 Vitest/Chrome 自验 + 最终独立 QA 真实 Chrome 复验通过|无已知实现遗留；已按“先 QA 后关闭”顺序关闭（2026-12-25）|
|#3 [P1] Replay 复核不换题且污染帮助|核心|显式 `intent='recheck'` 不写帮助曝光并换新复核题；再交卷 `help_state='none'`、`novel=true`|整合自验 + 最终独立 QA 真实 Chrome 复验通过|无已知实现遗留；已按“先 QA 后关闭”顺序关闭|
|#4 [P2] Live 待核只有只读刷新|核心|Live `pending` 说明已有评估结论并给复核主操作；1 次点击进新题、新增模型调用 0|整合自验 + 最终独立 QA 真实 Chrome 复验通过|无已知实现遗留；已按“先 QA 后关闭”顺序关闭|
|#5 [P2] 自动换题后反馈不可见|B 路|`ActivityPanel` 顶部默认可见 `previous-attempt-feedback` 卡（含视口滚入与刷新保持）|整合自验 + 最终独立 QA 确认原文“自动换题首屏”路径全部通过|原路径已关闭；同卡片后续边界 #11（含 QA-R1）亦已闭环关闭|
|#6 [P2] 390px 触控尺寸不足|C 路|390px 下原 5 项失败控件全部 48px，全页可见控件 ≥48px、表单字号 16px、无横向溢出|整合自验 + 最终独立 QA 真实 Chrome 复验通过|无已知实现遗留；已按“先 QA 后关闭”顺序关闭|
|#7 [P3] 原答方位词反|B 路|改为“原答已提交并保存（见上方原答）”|整合自验 + 最终独立 QA 真实 Chrome 复验通过|无已知实现遗留；已按“先 QA 后关闭”顺序关闭|
|#8 [P3] 复核意图显示为巩固练习|核心|显式 `recheck` 统一产出 `purpose=recheck`；`independent` 的 `advance` 得 `followup` 巩固练习|整合自验 + 最终独立 QA 真实 Chrome 复验通过|无已知实现遗留；已按“先 QA 后关闭”顺序关闭|
|#9 [P3] 含“训练”离题漏报|C 路|去掉裸“训练”关键词后，“我想训练马拉松跑步”显示离题提示且 K1 相关原话不误报|整合自验 + 最终独立 QA 真实 Chrome 复验通过|无已知实现遗留；已按“先 QA 后关闭”顺序关闭|
|#10 [P3] 草稿冲突缺少警报语义|B 路|`draft-conflict` 具备 `role="alert"` 与双文本保留|整合自验 + 最终独立 QA Chrome CDP AX（`role=alert`、`live=assertive`、`atomic=true`）复验通过|无已知实现遗留；已按“先 QA 后关闭”顺序关闭|
|#11 [P3] 上一题反馈卡被换题通知或新答疑覆盖（最终 QA 新发现 F-1；含残留边界 QA-R1）|本地 Kimi Code|`controller` 维护按 `attempt_id` 的 `attemptFeedbackById`（当前题已评估且非过渡/在途消息时锁定；原子自动换题仅在“本会话内观察到从该 `attempt` 所属任务切到新任务”且 `snap.message` 命中收窄后的精确自动换题反馈文案时只锁一次；`beginEpoch` 重置任务上下文）。`previousAttemptFeedbackText` 优先读锁定快照；无内存快照时仅在 `snap.message` 仍为精确自动换题反馈原文时沿用，否则回退为按 `progress.state` 派生、注明“原答与结论以服务端记录为准”的安全说明，绝不把换题通知、新题答疑（含以“上一题”开头的回复）、帮助或过渡消息冒充上一题反馈|最终独立 QA 复验全部通过（`/tmp/swa-qa-r1-reverify/qa-r1-reverify-report.md`）：Vitest **60/60**（原 48 项哈希不变、独立 RED 4 项失败命中目标、探针 2/2 通过）；正式构建 `index-ox7HoIwc.js`；真实 Chrome 159 **4/4 主场景 + 补充跃迁探针全过**（QA-R1 连续 3 次前缀/非前缀 `ask` 与再刷新均保持安全说明、不刷新锁定与多跳显式换题、自动换题首屏/滚入/冷加载回退、在途提交刷新合法跃迁锁定）；**FakeTransport 27 次 = `llm_attempts` 27 行**（`3240` token），**0 非回环、0 `pageerror`、0 真实付费模型**|无已知实现遗留（无内存快照且 `message` 被覆盖时按设计显示分类安全说明）；**已通过独立 QA 并由协调者关闭，GitHub 当前 `CLOSED`**。维护提示：前端精确换题文案集合与后端 `_safe_submit_message` 耦合，后端文案变更需同步前端常量与回归测试|
|#12 [P3] 普通答疑后的帮助状态显示英文 ask（最终 QA 新发现 F-2）|本地 Kimi Code|`labels.ts` 的 `helpStateLabel` 新增 `case 'ask'` 返回 `已记录答疑帮助`，覆盖帮助声明、结果页、导师面板、上一题卡与学习记录；其他帮助标签、分类与显式 `intent` 语义不改|首轮 Vitest 与真实 Chrome 验证通过；独立 QA 快速复验确认五处中文标签（含 `learning-records`）、SQL `ask` 曝光、再交卷 `help_state='ask'`/`assisted` 分类、显式 `advance`/`recheck` 零曝光零模型调用与 390px 表现全部通过（见 `/tmp/swa-qa-reverify-11-12/qa-reverify-report.md`）；#11 最终复验亦抽查无回归|已由独立 QA 复验通过后协调者关闭；本轮只读核对 GitHub 状态为 **`CLOSED`**|

**下一步建议（发布与汇总单待决策）**　**#2–#12 均已按“先独立 QA 复验通过，再由协调者关闭并附修复与验证证据”的正确顺序全部关闭**，GitHub 当前唯一开放的 Issue 是 **`#1`**（发布决策/验收汇总单）。修复代码、测试与相关文档的提交与推送**已完成**（修复提交 `b8cb774965c2bec7ecfa299cfedffabeda6d427c` 及独立文档提交均已推送 `origin/main`）；剩余事项为**发布与 `#1` 决策**：① 是否替换 `apps/web/dist` 并将本机 `18742` 发布为新版产物（`18742` 当前仍伺服旧版 `index-uGWijhpD.js`，推送代码不等于发布上线）及发布后冒烟核对；② `#1` 汇总单如何处理（保留待发布后关闭或另行决策）；③ 是否及何时部署正式环境/云端发布。上述发布与 `#1` 处理均由协调者与业主另行决策，本次提交推送任务未执行任何发布动作。维护提示：前端 `LIVE_AUTO_SWITCH_FEEDBACK_MESSAGES` 精确文案集合与后端 `_safe_submit_message` 文案硬编码耦合（回放前缀与 `k1.submit_feedback_message` 耦合），后端文案变更需同步前端常量与回归测试。供应商权限、实扣对账与 P4 续学仍按各自独立条件验收。[交付清单与验证证据](docs/engineering/first-loop/delivery.md) · [待决事项与完成标准](docs/engineering/first-loop/delivery.md#下一步与完成标准)

|阶段|当前状态|依据|
|---|---|---|
|第一阶段 · 项目定义|V1.0 已确认归档|[第一阶段归档](archive/phase-1-v1.0.md) · [关键决策](docs/decisions/README.md)|
|第二阶段 · 产品设计与原型|已形成工作台设计、学习者模型和预设内容原型，供体验验证|[首页与知识宇宙](docs/product/prototypes/home.html) · [融合工作台原型](docs/product/prototypes/training.html?mode=adaptive) · [工作台设计](docs/product/learning-workbench.md) · [学习者模型](docs/product/learner-model.md)|
|第三阶段 · MVP 工程实施|P1 本机基础、P2 DeepSeek、P3 本机工作台已验收；#2–#12（含 QA 新发现的 #11、#12 与 #11 残留边界 QA-R1）均已通过独立 QA 复验并全部关闭（仅 #1 发布汇总单仍 OPEN）。工作台修复提交 `b8cb774` 与文档提交已推送 `origin/main`；`18742` 替换 `dist` 发布新版与 #1 处理仍属**发布待决策**事项，待业主/协调者决定。P2 Kimi 等产品 API 权限与产品 Key、P3 终验批次实扣、P4/P5 验收待办不变|[交付清单与并行修复整合进度](docs/engineering/first-loop/delivery.md) · [前端说明](apps/web/README.md)|
|正式用户与云端发布|待确认首版用户、目标覆盖、体验范围及发布条件，待独立验收|[首版范围](docs/product/mvp.md) · [详细需求稿](docs/product/mvp-prd.md) · [导师能力设计](docs/product/ai-tutor.md) · [技术架构提案](docs/engineering/architecture.md)|

面向全球个人学习者，从中文和英文起步，先在中国大陆验证，暂不规划企业业务。查看[战略与需求回顾](docs/product/strategy-review.md)、[市场定义与规模测算](docs/business/market-sizing.md)、[职场端竞品分析](docs/business/market-and-competitors.md)和[学生端市场与竞争格局](docs/business/student-market-and-competitors.md)。已拟定[职场端竞品对照试学手册](docs/operations/competitor-trial.md)，两端尚无同题实测结论。

**互动研究报告**　[职场专业学习市场与竞争格局](docs/business/reports/adult-market.html) · [学生数学学习市场与竞争格局](docs/business/reports/student-market.html)　可离线查看竞品矩阵、价格、情景测算与试验建议。

## 使命、愿景与产品定位

|层次|定义|
|---|---|
|使命|利用 AI 重构人类学习方式，让学习前所未有的高效。|
|愿景|让每个人都拥有一位伴随终身、真正理解自己的 AI 导师，让任何人都能突破知识获取的门槛，自由探索未知领域，持续拓展自身能力。|
|产品哲学|以人类知识的内在逻辑为基础，以每个人的认知发展为路径，通过 AI 重构知识的组织、传递、理解、内化与应用的全过程。|
|核心价值理念|以知识体系为基础，以能力体系为学习成果，以个人成长为长期目标。|
|产品定义（长期）|一个帮助每个人高效掌握知识、构建能力、持续成长的 AI 私人导师。|

**现阶段产品定义**　一款面向职场及专业人士，从真实学习目标出发，帮助用户系统、高效地掌握跨领域专业知识并形成实际应用能力的 AI Native 学习产品。

第一次了解项目，先读[产品定位](docs/product/positioning.md)，再看[两套学习方法](docs/product/methodology.md)与[关键决策](docs/decisions/README.md)。需要了解第一阶段的完整结论，可直接读[归档正文](archive/phase-1-v1.0.md)。

## 我们为谁解决什么问题

|方向|定位与学习成果|现有试学入口|
|---|---|---|
|学生|学科学习与认知成长。让学生从问题出发，理解知识的底层逻辑，沿自己的认知路径建立学科体系。|[数学地图](content/student/mathematics/README.md) · [在数字出现之前](content/student/mathematics/units/n01a/README.md)|
|职场及专业人士|跨领域学习与专业能力提升。从实际任务反推所需知识，按需深入到能独立交付或作出专业判断。|[AI 大模型应用设计与评估](content/adult/ai-applications/README.md) · [AI 客服能承诺今天发货吗？](content/adult/ai-applications/first-lesson.md)|

已确定的产品形态是 AI 学习工作台，以自然对话为入口、动态教材为长期知识载体。第一阶段已准备教案、带课指令和试用记录模板。教学效果、使用需求与付费意愿仍待验证。

## 从哪里开始工作

|入口|负责的工作|当前可以推进的事|
|---|---|---|
|[商业与战略](docs/business/README.md)|市场、竞争、商业模式、定价、财务与品牌|比较不同职场场景的需求频率、替代方案和付费主体|
|[产品规划与设计](docs/product/README.md)|用户研究、核心体验、需求、设计与版本范围|确定首批用户和第一个可独立验证的学习成果|
|[技术与研发](docs/engineering/README.md)|架构、模型、数据、接口、质量、安全与部署|按[首轮验收](docs/engineering/first-loop/README.md#6-验收清单)验证真实模型下的全链重启续学|
|[用户与运营](docs/operations/README.md)|招募、首次体验、留存、反馈和实验|按[试用方案](docs/operations/evaluation.md)记录独立完成和复访表现|
|[教研与知识资产](content/README.md)|学生和职场端的课程、指令、作品与材料|选择单元试教，记录哪些提示有效、哪些会过早透露答案|

## 哪些已经决定

第一阶段确认了两端定位、两套学习方法、共同工作台、首轮实验学科和按学习进度调整计划的原则。第二阶段已确认[职场优先、学生端独立教研](docs/decisions/d006-initial-audience.md)、[从一次任务走向系统学习](docs/decisions/d007-systematic-learning.md)、[通用底层、垂直验证](docs/decisions/d012-learning-scope.md)及[目标市场与客户](docs/decisions/d013-market-and-customers.md)。首批具体岗位和场景、是否拆分发布、商业模式、最小可用产品范围与技术选型仍待决定。

- [决策索引](docs/decisions/README.md)保留每项选择的理由、影响和重评条件。新增决策可复制[决策模板](docs/decisions/template.md)。
- [归档索引](archive/README.md)区分随项目更新的工作文档与确认当日的快照。最新版本为[第一阶段 V1.0 压缩包](archive/phase-1-v1.0.zip)。

## 文档约定

路径使用小写英文和连字符。目录首页统一为 `README.md`，正文和标题使用中文。每项结论只在主文档中维护，其他页面用相对链接引用。核心文档标明状态、版本和更新日期。修订沿用稳定文件名，确认新阶段后另存快照。

原始访谈、可识别的学习记录、密钥与敏感经营材料不进入普通项目文档。学习后端维护在 [apps/learning](apps/learning/README.md)，评测工具维护在 [tools/model-eval](tools/model-eval/README.md)。
