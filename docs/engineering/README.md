# 技术与研发

[项目首页](../../README.md) · [产品规划](../product/README.md) · [教研资产](../../content/README.md) · [决策索引](../decisions/README.md)

**职责**　把学习体验转成可实现、可评测、能持续交付的系统，说明可靠性、隐私、响应速度和成本之间的取舍。

## 当前专题 · MVP 工程实施

- [通用 LLM 代理与账本](llm-gateway.md)　[D025](../decisions/d025-llm-gateway.md) 确认 DeepSeek、Kimi 和用户、供应商两种成本视角。
- [P1 学习后端](../../apps/learning/README.md)　开发与测试环境、学习接口、独立执行进程和账本。
- [P2 K1 真实导师与独立评估](first-loop/p2-k1-live.md)　模型职责、证据规则、故障恢复与两家供应商的对账方法。
- [D024 技术基线](../decisions/d024-mvp-stack.md)　P1 实施范围、主要取舍与重评条件。
- [模型同题评测与费用](first-loop/model-evaluation.md)　中国大陆候选、调用预算与盲评方式。
- [工程实施清单](first-loop/delivery.md)　环境检查、工作包、首个交付与验收条件。

## 第一个真实 AI 学习闭环

[D023 验证场景](../decisions/d023-first-loop.md) · [《大模型是如何训练的》详细设计](first-loop/README.md) · [接口、状态与恢复](first-loop/contracts.md) · [教研材料](../../content/adult/ai-applications/training-loop.md) · [离线校验](first-loop/verify.py)

P1 先验证学习事实与停点在进程重启后仍可用。P2 再以一项可独立验证的解释任务接通真实导师和评估。数值校验、回放、在线模型和用户独立作答分别验收。

## MVP 技术架构设计

- [总体架构与技术栈候选（V0.2）](architecture.md)　模块划分、前后端协作、可执行交付与方案比较。
- [AI 主导师运行与 Agent 架构（V0.1）](tutor-runtime.md)　事件、教学动作、工具、评估、任务状态与恢复。
- [领域知识与个人长期记忆（V0.1）](knowledge-memory.md)　公共知识图谱、个人学习事实、能力证据、回顾、知识更新与数据控制。

三份文档描述目标架构，已实现范围和实测结果以[实施清单](first-loop/delivery.md)为准。

## 当前输入与待决策事项

现有材料包括产品设计、教案、原型和首轮接口草案。[AI 私人导师能力体系与自主教学机制](../product/ai-tutor.md) 提出了八项内部职责、协作和导师评测场景。[技术基线](../decisions/d024-mvp-stack.md)已给出试用建议，正式模型、部署与生产环境待验证。

|现有任务|适合先验证的工程问题|
|---|---|
|[小兔订单与收信](../../content/student/mathematics/units/n01a/tutor.md)|收信人只能看到订单与通用图例。如何验证带课者知道的答案不会泄露？|
|[客服承诺审核](../../content/adult/ai-applications/first-lesson.md)|缺证据、查询超时和已有明确承诺时，系统能否给出不同且可核对的反馈？|
|[续学与复访](../operations/evaluation.md)|能否保留停点与提示程度，并在独立复测前避免透露旧解法？|

## 近期工作

按[首轮验收清单](first-loop/README.md)完成真实模型与进程重启验证，再扩展到上表中的其他案例。使用虚构或去标识材料。待产品范围明确后，用相同案例比较实现方案的质量、时延和成本，再记录选型理由。

## 后续资料归属

|主题|有材料时记录什么|
|---|---|
|架构 Architecture|系统边界、依赖、方案比较与演进约束|
|人工智能 AI|模型选择、智能体职责、上下文与记忆机制|
|数据 Data|知识关系、学习证据、来源、保留和删除规则|
|接口 API|服务契约、错误处理、版本兼容|
|质量 Quality|工程测试、模型评测、回归案例与发布条件|
|安全 Security|隐私、访问权限、敏感数据和密钥管理原则|
|基础设施 Infrastructure|部署、监控、故障恢复和成本控制|

实现代码与部署配置随技术选型落地。此处只维护研发文档和相关决策的链接。
