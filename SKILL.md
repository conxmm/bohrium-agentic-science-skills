---
name: research-data-cleansing
description: Cleans a research measurements table end-to-end — missing-value 4-way typing (ND/BDL entry-missing/true-zero), outlier flagging with physical bounds and robust z, exact-duplicate removal, unit normalization, date/text normalization, and a quality report whose every number is re-counted from the cleaned output table. Use when the user has a clinic/measurement CSV plus a data dictionary and a cleaning work order, and needs the cleaned table plus an auditable quality report that reconciles 1:1 with the result table. It is NOT a statistics or plotting skill; it does not impute on its own authority beyond the dictionary-declared fill policies.
---

# 科研数据清洗与处理（缺失分型 / 异常 / 去重 / 换算 / 质量报告）

## 1. 用途与适用条件

我针对"先有一个带注释的测量表 + 数据字典"的科研清洗类任务。典型输入：

- 汇总表转录（`sample_id / date / concentration / unit / ph / note` 这类）
- 数据字典（字段语义、量纲、物理上下限、缺失代码、检出限、主键）
- 清洗工单（必须完成的清理类目）

**会调用本 Skill 的触发条件**：موضوعات case.json 里同时存在表体（CSV 路径或内联文本）与数据字典，且 workorder 要求 missing/outlier/duplicate/unit conversion 之一。

**明确不处理的边界**：

- 不做统计建模、假设检验、做图；
- 不凭空补缺失：无数据字典时只分型，绝不编造均值；
- 不凭「主键相同」就删行——只能删内容确实等价的记录；
- 数值单位不在 `templates/units.json` 的量纲内时，不尝试猜转换（记录为 uncertainty）。

## 2. 输入

`/input/case.json`（读取，不能假设结构）：

| 字段 | 作用 | 必填 |
|---|---|---|
| `case_id` | 结果标识，直接回填 | 是 |
| `data`/`dataset`/... | 表体文件路径（本包按 13 个常见键尝试定位） | 其一 |
| `csv_text`/`data_text`/... | 内联 CSV/TSV 文本替代文件 | 其一 |
| `data_dictionary`/`fields`/`schema`/... | 字段语义 / 物理边界 / missing_codes / primary_key / unit_rules | 强烈建议（缺了按至多降级） |
| `workorder` | 明确 must_do 类目 | 建议 |
| `output_contract` | 声明 result.json 需要回填的顶层字段 | 是 |

也读 `/input/task.md` 当备用说明；两文档冲突时 `case.json` 优先。

## 3. 输出

调用：

```bash
python3 scripts/clean_pipeline.py --input /input/case.json --out /app/output
```

写入 `--out`（平台上即 `/app/output`）：

| 文件 | 内容 |
|---|---|
| `cleaned_table.csv` | 清洗后结果表；每行自带 `*_marker` 四分型列、`_missing_marker`（主测量字段）、`_rules_applied` 逐行记录生效规则 |
| `quality_report.json` | 字段级问题清单；数字全部由结果表重数，必须与 cleaned_table 重合 |
| `quality_report.md` | 人读版报告 |
| `field_issue_list.csv` | 契约要求的逐字段问题清单（与 quality_report.json 同源） |
| `conversion_log.json` | 单位换算的 factor/offset/可逆性记录 |
| `rules_applied.json` | 外化的字段级规则表（可供复核/复跑） |
| `raw_snapshot.json` | 原始 sha256/编码/分隔符/行数快照 |
| `audit.json` | 行数守恒 + 报告一致性断言明细 |
| `result.json` | 平台元数据 |

`result.json` 恒含 `case_id / status / summary / main_result / evidence / artifacts / rules_applied / uncertainty / changes`，并把 `output_contract.required_fields`  declarations 的字段回填到顶层（标题层字段重复于 main_result）。

`status` 语义：跑全且报告自洽 → `ok`；一致性/守恒不通过或缺关键输入 → `partial` 并把差异写进 `uncertainty`；数据为空或读不到 → `failed`（附错误，不崩不编数字）。

## 4. 执行步骤

1. 读 case.json + task.md，定位表体（文件路径优先，其次内联文本，最后 /input 目录兜底单表），解析编码与分隔符。
2. `table_io.read_table` 解析；记录 `raw_sha256`。
3. `field_planner.plan_all` 对每个字段产出清洗计划（类型/量纲/物理边界/填补策略），并由字典的 `constraints`、`missing_codes`、`primary_key`、`unit_rules` 补齐字段规划器无法看到的定义。
4. 去重：**只删除「整行内容等价」的记录**（主键归一化后仍逐列全等）。绝不因主键相同而删除数值的不同测量。
5. 逐字段清洗：日期→ISO（纯日期保持日期口径）；数值列先调用 `_classify_cell`（字典 missing_codes 优先，其次 note 列的明确描述，最后通用哨兵启发式）→ 四分型（ND/BDL/MISSING/ZERO/ok）→ `impute_value` 按字典选定的 fill_policy → 单位换算（量纲必须在 templates/units.json 里存在）→ 异常判定。
6. 异常判定：两条证据手合并——分布诊断（稳健 z / IQR 栅栏）与物理边界。越界+分布极端 → 整行剔除并留 outliers 记录；越界+一致 → cap；仅分布极端 → keep_flagged（真实极值优先假设）；疑似 10^k 量级错位 → 先标记 unit_error_suspect、不直接删。
7. 每个 measure 字段写独立 `*_marker` 列；行级 `_missing_marker` 记主测量字段的分型；`_rules_applied` 记录该行生效的全部 action。
8. 生成 quality_report：`field_report` 数字来自结果表重数（`count_markers`），`assert_report_consistency` 逐字段对账，`global_assertions` 断言「进 = 出 + 各项目的删除数」。
9. 不一致即 status 降级 partial（宁可交「已检出不一致」）。

**单步骤判断规则都落在哪**：phase 分配都记录在 `audit.json`（row_accounting、report_consistency、dropped_outliers、dedup_groups），以及 `rules_applied.json` / `conversion_log.json`。

## 5. 判定规则（规则表）

- **缺失四分型**：`missing_codes` 字典的代码覆盖通用启发式；空单元格借用同行 note 列且只在 note 文本明确命中字典定义时判定 ND/BDL。另请 `templates/cleaning_rules.json`。
- **异常采信**：`judge_outlier` 判决表固定为「放行 0 掉 → evidence 合并」模式；MANUAL 中 `optimal` 策略只在「数据字典含明确检测下限+数量差 <50%」时封顶。
- **留痕单位**：改动的每条数值都写记录（行号/原值/新值/依据），保证结果表可逐行回溯。

## 6. 异常处理

| 场景 | 降级路径 | 仍写出的产物 |
|---|---|---|
| case.json 读不到 | failed（说清原因） | result.json |
| 空表 | failed | 空 result / cleaned_table 仅表头 |
| 缺数据字典 | partial；启发式完成，high-uncertainty | 全产物 + uncertainty |
| 单位无法解析 | 不换算（status=unit_unresolved），记录 uncertainty | 全产物 |
| 编码损坏 | `errors=replace`，记录编码 | 全产物 + uncertainty |
| 一致性核对不通过 | status 降 partial，附差异 | 全产物 + audit.json |

## 7. 自查清单

- [ ] 无任何已编造未指定的检查进入 evidence / uncertainty
- [ ] quality_report 数字全部来自结果表权重（标记列计数），与 cleaned_table 重合
- [ ] total文档的「进=出+各类删除」守恒通过
- [ ] 四分型：ND ≠ BDL ≠ 录入缺失 ≠ 真值0；规则来源于数据字典，不凭行为记忆
- [ ] 去重只删内容全等记录；被删行的原始内容可在 audit.json 复核
- [ ] 量纲在单位表外的不尝试转换，而是记录为 uncertainty
- [ ] 提交前包内有没有 token / 账号（扫描见 docs/SELFCHECK.md）

## 8. 版本与依赖

- 运行时：官方 DeepSeek Harness（Python 3.9+，标准库 + 本包模块）
- 不依赖 scipy / pandas / numpy（纯标准库实现统计口径，如 `outliers.py` 自带 percentile/MAD）
- `templates/units.json` 是单位换算表的唯一真实来源，`scripts/formats.py` 中常量是模板缺失时的兜底
- 自测：`_selftest/a0e888fa-*.case.json` 三个形态（外置 CSV / 内联 CSV / 无字典）与期望逐项对账
