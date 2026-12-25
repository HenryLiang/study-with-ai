# 产品规划与设计

[项目首页](../../README.md) · [商业与战略](../business/README.md) · [教研资产](../../content/README.md) · [决策索引](../decisions/README.md)

**职责**　把用户问题转成可体验、可检验的产品流程，明确本阶段优先做什么、怎样验收，以及哪些需求可以延后。

## 已确认的设计依据

|文档|用来回答|
|---|---|
|[使命、愿景与产品定位](positioning.md)|产品哲学和核心价值理念如何指导取舍？长期与现阶段分别提供什么产品？|
|[通用底层、垂直验证](../decisions/d012-learning-scope.md)|哪些能力跨领域共用，如何检验学习效率？|
|[学习方法论总纲](methodology.md)|对话、动态教材、知识地图、个性化路径与计划如何配合？|
|[AI 教学自主权](../decisions/d020-teaching-autonomy.md)|导师如何回顾学习历程、直接调整路径、检查调整是否有效？|
|[个人成长空间](../decisions/d021-learning-growth-space.md)|后台模型、学习档案、知识与能力地图如何连接长期成长？|
|[个人知识网络](../decisions/d009-personal-knowledge.md)与[能力判断](../decisions/d010-learning-outcomes.md)|AI 如何从已有积累定制学习，怎样判断能否独立运用？|
|[动态案例教学与主动推荐](current-events.md)|何时用真实事件帮助学习，何时保持安静，用户如何控制推荐？|
|[首轮试用方案](../operations/evaluation.md)|怎样检验换情境后还会用，以及哪些帮助可以撤掉？|

## 第三阶段 · MVP 范围与验证设计

[首版产品范围与验证设计（V0.2）](mvp.md) · [MVP 详细产品需求（V0.1）](mvp-prd.md)。[D022](../decisions/d022-mvp-general-learning.md) 已确认从首版构建通用 AI 学习能力，以 AI 专业领域为首个验证场景。需求稿沿七项核心功能细化信息架构、行为规则、质量与端到端验收。具体需求、首发岗位、发布方式、商业和技术方案待确认。

**当前专题 · AI 私人导师内部能力**　[能力体系与自主教学机制（V0.1）](ai-tutor.md)。定义主导师、目标诊断、知识、路径、教学、评估、记忆和教学反思的职责，提出运作方式与导师评测方案，对应[技术架构](../engineering/architecture.md)和[首个真实学习闭环设计](../engineering/first-loop/README.md)。

## 第二阶段 · 产品战略与设计

**AI 私人导师如何认识一个人**　[学习者模型草案](learner-model.md) · [判断面板预览](prototypes/adaptive-insight.png)。在融合工作台选对首题后，打开「导师的判断」并补充「我只是猜的」，观察教学调整。

**核心功能与学习工作台**　[设计与试用口径](learning-workbench.md) · [工作台预览](prototypes/study.png)。在[原型首页](prototypes/home.html)选择「进入练习」，体验从判断、改写到换题和回顾。

[大模型是如何训练的 · 融合工作台](prototypes/training.html?mode=adaptive) · [预览](prototypes/adaptive-entry.png) · [四版对照](prototypes/training.html)。根据知识内容、作答和主动反馈，在对话、教材、实验与项目之间调整。原型用预设规则演示。

已确认[优先服务职场及专业人士](../decisions/d006-initial-audience.md)，以[系统性专业学习](../decisions/d007-systematic-learning.md)为核心。学生端继续独立开展数学教研。

[产品战略与研究范围](strategy-review.md)已确认。产品面向全球个人学习者，从中文和英文起步，先在中国大陆验证，暂不规划企业业务。已有[市场与竞品分析](../business/market-and-competitors.md)。[首轮体验](brief.md)保留候选场景与试学流程，具体岗位、首版范围和发布方式仍待决定。

首轮优先研究[三类职场学习动机](../decisions/d008-learning-motivations.md)。[从工作目标到跨领域知识积累](research/knowledge-connections.md)记录首次反馈、入口偏好和待验证的跨领域学习需求。

[D011 已确认分阶段方向](../decisions/d011-learning-recommendations.md)。启动阶段先用[模型评估试教样例](../../content/adult/ai-applications/model-comparison.md)验证课内案例的学习价值。B 阶段再验证[用近期事件邀请中断学习的用户回来续学](../operations/learning-return.md)。

## 首页原型 · 导师对话与知识地图

[打开融合版](prototypes/home.html) · [首页预览](prototypes/home-fusion.png) · [展开后的知识宇宙](prototypes/knowledge-universe.png) · [三套初稿对照](prototypes/compare.png)

首页保留简洁地图。点击地图右上角的「展开」探索知识宇宙，实线表示分支，虚线表示跨分支关联。可拖动画布、点选星球、切换领域全景与个人进度。「定位」找回选中的星球，点击缩放百分比恢复全景。「收起」带着当前节点回到首页。

[D019 首页方向](../decisions/d019-tutor-map.md)已确认，具体布局待试用。用浏览器打开 HTML，输入“RAG”观察地图定位，点“概率”后追问“举个例子”，再从“应用评估”进入订单练习。通过“我的积累”查看笔记与练习记录。手机上从右上角菜单进入。

页尾保留[原方案 A](prototypes/home-a.png)、[B](prototypes/home-b.png)、[C](prototypes/home-c.png)的切换入口。示例进度、导师预设回应和本次试答仅在页面内演示，刷新后重置。

## 后续资料归属

|主题|有材料时记录什么|
|---|---|
|用户研究 Research|访谈问题、去标识的行为观察及相反证据|
|用户画像 Personas|任务、使用环境、已有能力、决策和付费关系|
|路线图 Roadmap|阶段目标、依赖关系和继续投入的条件|
|产品需求 Requirements|需求文档、正常与异常流程、验收标准|
|核心体验 Experience|用户旅程、信息架构、学习中断与恢复|
|设计 Design|原型、界面规范、可用性测试和修改理由|
|最小可用产品 MVP|首版验证假设、纳入与排除项、成败依据|
