# K1 理由评分 · 离线评测工具

[技术选型](../../docs/decisions/d024-mvp-stack.md) · [评测设计和价格来源](../../docs/engineering/first-loop/model-evaluation.md) · [K1 教学目标](../../content/adult/ai-applications/training-loop.md)

从仓库根目录运行。工具只读本地输入，不会请求模型。虚构题、提示和标准属于第一轮小样本回归集，不能据此推断真实教学效果。

|用途|命令|
|---|---|
|运行回归测试| `python3.12 -B tools/model-eval/test_bench.py` |
|计算每次学习预算| `python3.12 -B tools/model-eval/bench.py estimate` |
|向标准输出导出 8 条盲题| `python3.12 -B tools/model-eval/bench.py export` |
|读取一轮返回并评分| `python3.12 -B tools/model-eval/bench.py score FILE --rate kimi` |

1. 保留 [cases.json](cases.json) 在本地。只将每条导出的 prompt 作为一次独立模型输入，id 留作本地关联。模型负责评价原答理由，选项方向由学习应用另行核对。
2. 将 FILE 替换为受控位置中的 UTF-8 JSONL 响应文件。每行包含导出的 id、模型原始输出字符串 output、非负整数 input_tokens 和 output_tokens，以及非负毫秒数 latency_ms。三项计量各自上限为 10⁹。每轮每题最多一行，不使用 Markdown 包装。暂不自动调用供应商，原始响应不提交仓库。
3. `ds-low` 和 `ds-peak` 分别代表 DeepSeek Flash 空闲和高峰费率。`kimi` 对应 Kimi K3.1 Pro 的历史标准实时费率，`qwen` 同样留给旧记录复算。每个文件只用一个费率。重试、缓存和跨时段请求按[代理账本](../../docs/engineering/llm-gateway.md)明细汇总，每个请求 ID 保留一份。没有实际用量的请求需单列核查。
4. 模型原始输出应为一个仅有 result 和 quote 的 JSON 对象。result 可为 met、unmet 或 unclear，quote 是作答中非空的连续原文。结构和原文校验通过只代表格式有效。引用与结论之间的语义关系仍需抽查。

## 怎么读结果

|字段|解释|
|---|---|
|total、valid、correct|应答总数、通过格式和引用核查的条数、与预期结论一致的条数|
|failed、missing、incorrect|已返回但结构或引用不合格、缺失、格式合格但结论错误|
|false_met|把未达到标准或待核的理由误判为合格，属于 incorrect 的子集|
|error_ids|需要复查的全部题号，包含缺失、无效和判错|
|p50、p95、cost_cny|已收记录的延迟分位数（毫秒）与人民币费用。已计量的无效或错误结果也计入|

仅八题全部正确时 passed 为真、退出码为 0。存在缺失、无效引用或错误结论时退出码为 1。文件格式、重复题号、未知题号或计量异常时退出码为 2，需修正输入后重跑。模型通过此回归集后再做独立留出题和真实用户测试。
