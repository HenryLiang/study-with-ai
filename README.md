# Study with AI · 创业项目总览

## 项目进度 · 2026 年 12 月 25 日

**当前交付为 P3 本机单目标试用。** 可用 DeepSeek Flash 练习「目标词概率变化与训练损失的关系」，工程记录简称 K1。真实浏览器终验 16/16 通过，Orca 已关闭 P3 事项。后续易用性改版已落实正式前端并完成工程自验，尚未发布到 18742，待独立 QA。正式用户形态以自然表达目标为入口，覆盖目标理解、带学、独立检验和续学，具体开放范围与云端发布仍待确认。[本机试用与验收](docs/engineering/first-loop/delivery.md#p3-真实在线终验与本机交付) · [改版工程记录](docs/engineering/first-loop/delivery.md#p3-工作台改版工程落实--2026-年-12-月-25-日)

|阶段|当前状态|依据|
|---|---|---|
|第一阶段 · 项目定义|V1.0 已确认归档|[第一阶段归档](archive/phase-1-v1.0.md) · [关键决策](docs/decisions/README.md)|
|第二阶段 · 产品设计与原型|已形成工作台设计、学习者模型和预设内容原型，供体验验证|[首页与知识宇宙](docs/product/prototypes/home.html) · [融合工作台原型](docs/product/prototypes/training.html?mode=adaptive) · [工作台设计](docs/product/learning-workbench.md) · [学习者模型](docs/product/learner-model.md)|
|第三阶段 · MVP 工程实施|P1 本机基础、P2 DeepSeek 和 P3 本机工作台已验收；P3 易用性改版工程自验完成，待独立 QA。P2 Kimi 等正式产品 API 权限与本机产品 Key。P3 终验批次控制台实扣待核。P4 全链重启续学与 P5 扩展待验收|[分阶段实施与验收](docs/engineering/first-loop/delivery.md#工作包与验收) · [改版工程记录](docs/engineering/first-loop/delivery.md#p3-工作台改版工程落实--2026-年-12-月-25-日)|
|正式用户与云端发布|待确认首版用户、目标覆盖、体验范围及发布条件，待独立验收|[首版范围](docs/product/mvp.md) · [详细需求稿](docs/product/mvp-prd.md) · [导师能力设计](docs/product/ai-tutor.md) · [技术架构提案](docs/engineering/architecture.md)|

**下一步建议**　由独立 QA 复测本轮首次进入、学习、求助、独立检验、交卷后反馈和继续/复核，再决定是否发布到本机试用。供应商权限、实扣对账与 P4 续学各有独立验收条件。[业主反馈与体验检查点](docs/engineering/first-loop/delivery.md#业主试用反馈与体验建议) · [改版工程记录](docs/engineering/first-loop/delivery.md#p3-工作台改版工程落实--2026-年-12-月-25-日) · [待决事项与完成标准](docs/engineering/first-loop/delivery.md#下一步与完成标准)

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
