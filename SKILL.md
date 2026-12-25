---
name: multi-step-analysis-pipeline
description: Runs a research analysis as an explicit multi-stage pipeline — import, field processing, statistics, figure, report — where every stage records its input, rule, result and failure state so a failure can be located instead of restarting, derived quantities such as within-subject delta are declared, missing rows are dropped and counted rather than silently zeroed, and every number in the final report traces back to a stage intermediate. Use when someone hands over a raw table with a one-line request like "compare these arms and give me something for the group meeting", or when an analysis has to be reproducible end to end.
---

# 多步骤数据分析流水线（五段编排 / 每段四元组 / 数字可回溯）

## 1. 用途与适用条件

科研人员交给 Agent 的往往是一批原始表格加一句话需求：「这份记录里缺失和重复怎么处理，几个组之间有没有差异，最后给我一份能放组会材料的说明」。这类任务的真实形态是**多步骤编排**，任何一步口径走偏，后面全部失真。

**触发条件**：`/input/case.json` 提供原始数据表（`materials.data_csv` 或同类键），且任务要求「从原始表推进到可交回的报告」而不是单一计算。

**明确不做**：

- 不做实验设计、不做论文写作；
- 不在某段失败后假装后面的段落成功——失败段标 `failed`，后续段标 `blocked`；
- 不静默丢行：剔除多少行、按什么规则剔的，逐段记录；
- 不自行补造图形：出图失败就如实报告，不塞占位图。

## 2. 输入

`/input/case.json`：

| 字段 | 作用 | 缺省行为 |
|---|---|---|
| `case_id` | 结果标识 | `unknown` |
| `materials.data_csv` / `data` / `dataset` | 原始数据表 | 逐 `rglob` 兜底 |
| `materials.pipeline_spec` | `stages` / `must_record` | 用内置五段编排 |
| `output_contract.required_fields` | 必须回填的顶层字段 | 空 |

自动识别的关键列：分组列（`arm`/`group`/`treatment`/`condition`）、前测列（`baseline`/`pre`/`before`/`t0`）、后测列（`followup`/`post`/`after`/`t1`）。识别不到前测/后测时，取分组列之外的数值列前两列。

## 3. 输出

```bash
python3 scripts/multistep.py --input /input/case.json --out /app/output
```

| 文件 | 内容 |
|---|---|
| `result.json` | 契约字段齐全的结构化结果 |
| `stages.json` | 每段 `{name, input, rule, result, failure_state, status, blocked_by}` |
| `stats.json` | 描述统计与推断结果副本 |
| `report.md` | 人读版报告（含每段状态表） |
| `figure.svg` | 分组箱线图 |

顶层字段：`case_id / status / summary / stages / aggregate_numbers / figure_files / report / uncertainty / evidence / artifacts / rules_applied / changes / contract_coverage`。

## 4. 执行步骤（五段）

| 段 | 输入 | 规则 | 失败态 |
|---|---|---|---|
| `import` | case.json | 逐编码解码、自动识别分隔符、记录行列数 | 找不到文件 / 空表 → `failed`，整条链终止 |
| `field_processing` | 原始行 | 缺失与非数值**剔除并分类计数**，绝不当 0；派生 `delta = followup − baseline` | 清洗后无可用行 → `failed` |
| `statistics` | 清洗后行 | 检验在 **delta** 上做（前测后测属同一受试者，不独立）；Welch t + Cohen's d | 分组 <2 或方差为 0 → 该段 `failed`，后续段标 `blocked` |
| `figure` | 各组 delta | 箱线图（中位数 + IQR + 1.5×IQR 须），不画均值柱 | 绘图异常 → 该段 `failed`，报告仍产出 |
| `report` | 各段中间产物 | 正文每个数字取自 stages，**不新增计算** | — |

关键设计：**某段失败不影响已完成的段**。`import` 或 `field_processing` 失败才整体终止；`statistics` 失败时报告仍交付，只是明确写「未产出推断结论」并说明原因。

## 5. 判定规则

- **配对结构优先**：同一受试者的前测/后测不独立，比较对象是差值 delta，不是两组原始值。
- **缺失处理**：剔除并计数，`aggregate_numbers.n_rows_dropped` 与 `missing_by_field` 同时记录。
- **图型**：箱线图优先于均值柱——均值柱会掩盖分布形状与双峰。
- **数字回溯**：`aggregate_numbers` 的每个键都必须能在 `stages[].result` 或 `stats.json` 中找到来源。

## 6. 异常处理

| 场景 | 处理 | status |
|---|---|---|
| case.json 不可读 | failed + traceback 摘要 | `failed` |
| 找不到数据表 | `import` 段失败，链条终止 | `failed` |
| 空表 | 同上 | `failed` |
| 分组数 <2 | `statistics` 段 failed，后续 blocked | `partial` |
| 组内方差为 0 | 检验置空并说明 | `partial` |
| 缺 pipeline_spec | 用内置五段并声明 | `ok` |
| 绘图异常 | 该段 failed，报告仍出 | `partial` |

## 7. 自查清单

- [ ] 每个 stage 都含 `name/input/rule/result/failure_state`
- [ ] 失败段标 `failed`、后续段标 `blocked`，没有假装成功
- [ ] `aggregate_numbers` 里每个数字能回到某段结果
- [ ] 剔除行数与原因已记录，不是静默丢数据
- [ ] 前测/后测按配对处理（在 delta 上检验）
- [ ] 报告里没有出现未真正算出的数字
- [ ] 包内无 token/账号

## 8. 版本与依赖

- 运行时：官方 DeepSeek Harness（Python 3.9+，仅标准库）
- `scripts/mstats.py`：描述统计、Welch t、Cohen's d、正则化不完全 beta
- 图件为本包手写 SVG，无 matplotlib 依赖
- 已知限制：分组 >2 时只做主比较（前两组）与描述统计，不做全对比多重比较
