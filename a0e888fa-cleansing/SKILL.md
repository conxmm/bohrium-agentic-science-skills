---
name: research-data-cleansing
description: Cleans a research measurements table end-to-end — missing-value 4-way typing (ND/BDL/entry-missing/true-zero), outlier flagging with physical bounds and robust z, exact-duplicate removal, unit normalization, date/text normalization, and a quality report whose every number is re-counted from the cleaned output table. Use when the user has a measurement CSV plus a data dictionary and a cleaning work order, and needs the cleaned table plus an auditable quality report that reconciles 1:1 with the result table. It is not a statistics or plotting skill, and it does not impute beyond the dictionary-declared fill policies.
---

# 科研数据清洗与处理（缺失分型 / 异常 / 去重 / 换算 / 质量报告）

## 1. 用途与适用条件

本技能面向「带注释的测量表 + 数据字典」的科研清洗任务。典型输入：

- 测量表格（`sample_id / date / concentration / unit / ph / note` 这类）；
- 数据字典（字段语义、量纲、物理上下限、缺失代码、检出限、主键）；
- 清洗工单（需要完成的清理类目）。

**触发条件**：`/input/case.json` 同时存在表体（CSV 路径或内联文本）与数据字典或工单，且任务要求 missing / outlier / duplicate / unit conversion 中的任一项。

**明确不处理的边界**：

- 不做统计建模、假设检验或绘图；
- 不凭空补缺失：缺数据字典时只做启发式分型，不编造均值；
- 不因「主键相同」就删行——只删内容确实等价的记录；
- 量纲不在 `templates/units.json` 里的数值，不猜转换，记录为 uncertainty。

## 2. 输入

`/input/case.json`（必须读取，不假设结构）：

| 字段 | 作用 | 必填 |
|---|---|---|
| `case_id` | 结果标识，原样回填 | 是 |
| `data`/`dataset`/`data_path` 等 | 表体文件路径（`harness_io` 按常见键尝试定位） | 其一 |
| `csv_text`/`data_text`/内联文本 | 内联 CSV/TSV 替代文件 | 其一 |
| `data_dictionary`/`fields`/`schema` 等 | 字段语义 / 物理边界 / missing_codes / primary_key / unit_rules | 强烈建议 |
| `workorder` | 明确的 must_do 类目 | 建议 |
| `output_contract` | 声明 result.json 必须回填的顶层字段 | 是 |

同时读取 `/input/task.md` 作为说明补充；若两者冲突，以 `case.json` 为准。

## 3. 输出

调用命令：

```bash
python3 scripts/clean_pipeline.py --input /input/case.json --out /app/output
```

写入 `--out`（平台上即 `/app/output`）：

| 文件 | 内容 |
|---|---|
| `cleaned_table.csv` | 清洗后结果表；含每个测量字段的 `*_marker` 列、行级 `_missing_marker`、`_rules_applied` |
| `quality_report.json` | 字段级问题清单；所有计数由结果表重数得到，必须与 cleaned_table 一致 |
| `quality_report.md` | 人读版报告 |
| `field_issue_list.csv` | 逐字段问题清单（与 quality_report.json 同源） |
| `conversion_log.json` | 单位换算的 factor/offset/可逆性记录 |
| `rules_applied.json` | 外化的字段级规则表（可供复核/复跑） |
| `raw_snapshot.json` | 原始 sha256、编码、分隔符、行数快照 |
| `audit.json` | 行数守恒与报告一致性断言明细 |
| `result.json` | 平台元数据 |

`result.json` 恒含 `case_id / status / summary / main_result / evidence / artifacts / rules_applied / uncertainty / changes`，并把 `output_contract.required_fields` 声明的字段回填到顶层（同时保留在 `main_result`）。

`status` 语义：完整运行且报告自洽 → `ok`；一致性/守恒不通过或缺少关键输入 → `partial` 并把差异写进 `uncertainty`；数据为空或无法读取 → `failed`（附错误，不崩、不编数字）。

## 4. 执行步骤

1. 读取 case.json 与 task.md，定位表体（文件路径优先，其次内联文本，最后 `/input` 目录兜底单表），识别编码与分隔符。
2. `table_io.read_table` 解析表格；记录 `raw_sha256`。
3. `field_planner.plan_all` 为每个字段产出清洗计划（类型/量纲/物理边界/填补策略），并用数据字典里的 `constraints`、`missing_codes`、`primary_key`、`unit_rules` 补齐字段规划器未覆盖的定义。
4. 去重：只删除「整行内容等价」的记录（主键归一化后逐列仍全等）。绝不因主键相同而删除数值不同的合法测量。
5. 逐字段清洗：日期→ISO（纯日期保持日期口径）；数值列先用 `_classify_cell`（字典 `missing_codes` 优先，其次 note 列明确说明，最后通用哨兵启发式）得到 ND/BDL/MISSING/ZERO/ok 四分型，再按 `fill_policy` 调用 `impute_value`，再做单位换算（量纲必须存在于 `templates/units.json`）。
6. 异常判定：分布诊断（稳健 z / IQR 栅栏）与物理边界两条证据合并。越界且分布极端 → 整行剔除并在 audit 留证据；越界但分布不离群 → cap；仅分布极端 → `keep_flagged`（真实极值优先假设）；疑似量级错位 → 标记单位疑点，不直接删。
7. 为每个测量字段写独立 `*_marker` 列；行级 `_missing_marker` 取主测量字段的分型；`_rules_applied` 记录该行生效的 action。
8. 生成质量报告：`field_report` 的数字来自结果表重数，`assert_report_consistency` 逐字段对账，`global_assertions` 断言「进 = 出 + 各类删除」。
9. 任一断言不通过即把 `status` 降为 `partial`，并把差异写入 `uncertainty`；不掩盖不一致。

证据落点：`audit.json`（row_accounting、report_consistency、dropped_outliers、dedup_groups）、`rules_applied.json`、`conversion_log.json`、`raw_snapshot.json`。

## 5. 判定规则（规则表）

- **缺失四分型**：数据字典 `missing_codes` 覆盖通用启发式；空单元格可借用同行 note 列，但仅在 note 文本明确命中字典定义时判定 ND/BDL。详见 `templates/cleaning_rules.json`。
- **异常采信**：由 `scripts/outliers.py` 的判决表给出 verdict（drop / cap / keep_flagged / keep）与证据，所有决策写入 `field_actions` 与 `dropped_outliers`。
- **留痕**：每次值变更都记录行号、原值、新值、依据；可逐行回溯。
- **单位换算**：基准单位来自 `unit_rules.canonical`，换算表来自 `templates/units.json`，`formats.convert` 给出 factor/offset 和可逆标记。

## 6. 异常处理

| 场景 | 降级路径 | 仍写出的产物 |
|---|---|---|
| case.json 读不到 | failed（写明原因） | `result.json` |
| 空表 | failed | `result.json`、空表头 `cleaned_table.csv` |
| 缺数据字典 | partial；启发式完成并声明不确定性 | 全产物 + `uncertainty` |
| 单位无法解析 | 不换算（`unit_unresolved`），写入 `uncertainty` | 全产物 |
| 编码异常 | `errors=replace` 读取并记录编码 | 全产物 + `uncertainty` |
| 一致性/守恒不通过 | status 降为 `partial`，附差异 | 全产物 + `audit.json` |

## 7. 自查清单

- [ ] 报告中的每个数字都能在 `cleaned_table.csv` 复算出来
- [ ] 「进 = 出 + 去重删除 + 异常剔除」守恒通过
- [ ] ND / BDL / 录入缺失 / 真值 0 四类互不混淆
- [ ] 去重只删内容全等的记录，被删行可在 `audit.json` 复核
- [ ] 量纲不在单位表内时未尝试换算，并已记录
- [ ] 缺字典导致的 `partial` 已写入 `uncertainty`
- [ ] 包内无 token、账号、密码（用 `docs/check_submission.py` 扫描）

## 8. 版本与依赖

- 运行时：官方 DeepSeek Harness（Python 3.9+，仅标准库 + 本包模块）
- 不依赖 scipy / pandas / numpy（`scripts/outliers.py` 自带 percentile / MAD 实现）
- `templates/units.json` 是单位换算表的真实来源，`scripts/formats.py` 的常量仅作模板缺失时的兜底
- 自测样例：`_selftest/a0e888fa-*.case.json`（外置 CSV / 内联 CSV / 无字典三种形态），验证记录不进入提交包
