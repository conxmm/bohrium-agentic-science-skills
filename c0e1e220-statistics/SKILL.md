---
name: statistical-analysis-with-audit
description: Runs a full statistical analysis on a research data table and returns numbers with their computational basis — descriptive statistics with explicit missing-value handling, normality and variance-homogeneity checks BEFORE choosing a test, test selection externalized as an auditable rule table, effect sizes plus confidence intervals rather than bare p-values, Holm correction when several comparisons coexist, and an interpretation that states what the statistics do and do not show. Use when someone has grouped measurements and asks whether groups differ and by how much, or needs a p-value turned into a defensible sentence. It is not a data-entry, plotting, or power-analysis tool.
---

# 统计分析与结果解读（假设先行 / 效应量 / 区间 / 可复算）

## 1. 用途与适用条件

面向「有分组的科研测量表 + 一句研究问题」的统计推断任务：两组或多组之间有没有差异、差异多大、这个结论有多确定。

**触发条件**：`/input/case.json` 提供观测表（`materials.data_csv` 或同类键），且任务要求描述统计 / 假设检验 / 效应量 / 置信区间 / 结果解读中的任意组合。

**明确不做**：

- 不做实验设计、样本量估算、论文写作；
- 不做插补：缺失值只剔除并单独计数，不静默当 0；
- 不做图（那是可视化技能的职责）；
- 不实现正式 Shapiro–Wilk / Anderson–Darling；正态性用矩启发式并**明确标注这不是正式检验**。

## 2. 输入

`/input/case.json`：

| 字段 | 作用 | 缺省行为 |
|---|---|---|
| `case_id` | 结果标识 | `unknown` |
| `materials.data_csv` / `data` / `dataset` | 观测表路径 | 逐 `rglob` 兜底定位同名文件 |
| `materials.analysis_plan` | 主问题、α、需要报告的环节 | 用默认 α=0.05，并声明补齐 |
| `output_contract.required_fields` | 必须回填的顶层字段 | 空 |

也读 `/input/task.md`；`case.json` 优先。

`analysis_plan` 支持的写法：

```json
{"primary_question": "treated 与 control 的 value 均值是否有显著差异",
 "alpha": 0.05,
 "primary_comparison": ["treated", "control"]}
```

三种都能解析：`primary_comparison` 列表、`primary` 的 `"A vs B"` 字符串、`primary_question` 自然语言里点名的组。

## 3. 输出

```bash
python3 scripts/stats_analysis.py --input /input/case.json --out /app/output
```

| 文件 | 内容 |
|---|---|
| `result.json` | 契约字段齐全的结构化结果 |
| `stats_result.json` | 同内容副本（便于下游直接取数） |
| `stats_report.md` | 人读版报告（含校正对比表） |
| `stages.json` | 每步 `{name, input, rule, result, failure_state}` |

`result.json` 顶层字段：`case_id / status / summary / descriptives / assumption_checks / inference / effect_sizes / confidence_intervals / interpretation / uncertainty / evidence / artifacts / rules_applied / changes / stages / contract_coverage`。

`status`：`ok` 全流程完成；`partial` 检验不可用或关键前提缺失（解释文字会写"不给显著/不显著判断"）；`failed` 输入不可读（附 traceback 摘要，不崩）。

## 4. 执行步骤

1. 定位 case → 定位观测表（`materials` 键优先，其次顶层同名键，最后同级目录 `rglob`）。
2. 逐编码解码 CSV（`utf-8-sig` → `utf-8` → `gbk` → `latin-1`），自动识别 `,` / `\t` / `;` 分隔符。
3. 类型推断：某列 ≥ `max(3, n/2)` 个可解析数值即为数值列，其余为分类列。
4. 识别分组列（`group`/`arm`/`treatment`/`condition`/`class`）与测量列（`value`/`response`/`outcome`/`y`）。
5. 按组聚合，缺失单元格计数但不参与计算。
6. **先做假设检查**：矩启发式正态性 + Brown–Forsythe 方差齐性。
7. **再选检验**：`choose_test()` 依据上一步结论从规则表里选，不按 p 值反挑。
8. 计算：Welch t（Welch–Satterthwaite 自由度）、Cohen's d、Hedges' g 小样本校正、均值差 95%CI、各组均值 95%CI。
9. 两两对比全部计算，并给 Holm–Bonferroni 校正 p。
10. 生成解释：区分统计显著与实际意义，校正前后结论不一致时**必须同时呈现**。
11. 一致性自查：`interpretation` 里的每个数字都能在上游字段找到同值。

## 5. 判定规则（规则表）

| 情形 | 选择 | 依据 |
|---|---|---|
| 正态性启发式报警 | 非参数（Mann–Whitney / Wilcoxon） | 偏度峰度超阈 |
| 方差不齐（Brown–Forsythe p<α） | Welch t，不合并方差 | 合并方差会低估标准误 |
| 方差齐、n 充足 | 仍用 Welch t | 保守；与原假设结论通常一致 |
| 最小样本量 < 30 | Welch t + 声明小样本警告 | 不因小样本就换方法 |
| 组内方差为 0 | 返回"不可用" | 不硬算出 t=∞ 或 p=0 |
| 对比数 > 1 | 报告 Holm 校正 p | 族错误率膨胀 |

效应量判读惯例（Cohen，非绝对阈值）：`|d|<0.2` 可忽略，`0.2–0.5` 小，`0.5–0.8` 中，`>0.8` 大。

## 6. 异常处理

| 场景 | 处理 | status |
|---|---|---|
| case.json 不可读 | 写 failed + 失败原因 | `failed` |
| 找不到观测表 | 同上 | `failed` |
| 分组数 < 2 | 同上 | `failed` |
| 组内方差为 0 | 检验置空并说明 | `partial` |
| 缺失比例高 | 剔除 + 计数 + 写入 uncertainty | `ok` |
| 未提供 analysis_plan | 按字典序取前两组并声明 | `ok` |
| 主比较与计划不符 | 以计划为准 | `ok` |

## 7. 自查清单

- [ ] 报告里的 p、df、CI、效应量能在 `inference` / `effect_sizes` 里对上
- [ ] 方法选择理由写入 `inference.method_reasons`，不是事后编的
- [ ] 缺失值没有当 0 参与任何计算
- [ ] 多个对比时给了 Holm 校正 p，且解释里体现校正前后是否一致
- [ ] 检验不可用时没有输出"显著/不显著"
- [ ] 正态性明确标注为启发式而非正式 SW 检验
- [ ] 包内无 token/账号

## 8. 版本与依赖

- 运行时：官方 DeepSeek Harness（Python 3.9+，仅标准库）
- `scripts/mstats.py` 自带正则化不完全 beta（Numerical Recipes 连分数）、t 分布 CDF/分位数、Welch t、Mann–Whitney U（含结校正与连续性校正）、Wilcoxon 符号秩、Cohen's d
- 不依赖 scipy / statsmodels / numpy
- 可核验性：p 值由自实现 beta 函数算出，读数可手算复核
