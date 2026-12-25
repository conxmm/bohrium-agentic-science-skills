---
name: f2630d48-label-typeset
description: Use this skill to correct typos, missing scientific symbols, and non-standard units in scientific-plot labels, then typeset Chinese, English, or bilingual labels without overlap, truncation, or changes to non-target graphics. Trigger when a case supplies labels, exact replacement text or a CN/EN table, and a required output language.
---

# 科研图标签修正与中英双语排版

面向科研图中的**文字层**问题：在不改变图形结构、颜色和指示关系的前提下，按案例给定的准确文字修正标签，并按案例要求的语言版本重新排版。本 Skill 不调用生图模型重画图，也不自行翻译科学术语。

## 1. 用途与适用条件

### 解决什么问题

科研图常见三类标签缺陷：

1. 拼写与字符错误，例如 `Pore siz` 应为 `Pore size`；
2. 科学符号缺失或写法不规范，例如 `+-`、`ohm`、`umol/L`、`5x10-3`、`25℃`、`m s-1`；
3. 换成准确长文本或做双语版后，文字溢出框、压住图形、互相重叠、字号失衡。

本 Skill 的价值在于把“哪些字符必须改、允许改到哪里、不能改什么”变成可执行步骤，并留下可审计的“原文 → 修正后 → 依据”核对表。

### 触发条件

同时满足以下条件时使用：

- 输入包含一张或多张图及其待处理标签；
- 案例给出了准确替换文字，或给出了中英对照表；
- 案例明确指定输出语言（中文、英文或双语），或要求保持原文语言；
- 需要实际输出更新后的图稿，而不是只给建议。

### 明确不处理

- 不改写案例表之外的科学结论、数据、公式含义或单位值；
- 不自行翻译案例未提供的术语；缺译文时保留原文并标记 `untranslated`，绝不编造译文；
- 不为缩短文字而删除数字、单位、条件、括号内容、`n=`、`±` 区间等科学限定语；
- 不修改非目标图形：曲线、柱形、箭头、标记、颜色、坐标线、对象关系和布局；
- 不因任务提示词是中文，就把案例要求英文的图稿改成中文；
- 不把位图底图谎称为可编辑矢量；`base_png` 模式只输出局部擦除重绘后的 PNG；
- 不截断长标签；只能换行、缩字号或小幅避让。

## 2. 输入

平台运行时读取以下文件：

| 路径 | 作用 | 读取策略 |
|---|---|---|
| `/input/case.json` | 案例输入、标签、目标语言、输出契约 | 必须读取；缺文件立即诚实失败 |
| `/input/task.md` | 任务说明与语言措辞提示 | 容错读取；仅用于提示语言版本，不用于覆盖案例语言 |
| `/app/work` | 工作目录 | 可写、可丢弃；脚本不依赖其内容 |
| `/app/output` | 结果目录 | 所有运行产物必须写入此处 |
| `/skills/weekly-skill` | Skill 实际挂载位置 | 脚本通过自身路径定位 `templates/` |

### `case.json` 关键字段

必须读取：

- `case_id`：原样回填到 `result.json`；
- `figures`（或 `figure_list`、`panels`、`graphics`）：图列表；
- 每张图的 `figure_id` 与 `labels`；
- 每条的 `label_id`、`original`、`match`（可选）、`box`（可选）、`role`（可选）、`align`（可选）、`max_lines`（可选）；
- `language`、`output_language`、`language_mode`、`requirements.language` 等案例级语言字段；
- `correction_table` 或 `corrections`：案例给定的权威修正表。

容错读取：

- `labels[].corrected`、`labels[].reason`：标签级直接给定的准确文本；
- `labels[].zh`、`labels[].en`：案例给定的中英译文；
- `labels[].source_lang`：原文语言；缺省时按字符构成判断；
- `figures[].language`：单图语言覆盖；
- `base_svg`：内联 SVG，或 `base_svg_path` 指向输入目录中的 SVG 文件；
- `base_png` / `image_path`：位图底图；
- `shapes`：结构化图形规格，用于 `spec` 重建模式；
- `protected_regions`：需要避让的图形区域；
- `output_contract`：回填进 `result.json.main_result.output_contract`。

`box` 缺省时，脚本会按 SVG 中匹配到的 `<text>` 锚点估算占位框；估算框只用于排版，不改变图形。

### 语言优先级

语言决策严格按以下顺序，**提问本身的语言不参与决策**：

1. 案例级明确要求：`language.required`、`output_language`、`language_mode`、`requirements.language`；
2. 单图覆盖：`figures[].language`；
3. 标签同时提供 `zh` 与 `en` 时，按案例全局语言或保持原文语言处理；
4. 以上全部缺失时，才解析 `task.md` 中的“英文/中文/中英双语”等措辞；
5. 仍无法判定时保持原文语言（`preserve`）。

当 `task.md` 说“统一成中文”，但案例要求英文时，必须输出英文，并在 `language_report.json` 记录 `trap_avoided`。示例 `examples/example_case.json` 就是这一情形：`case.language.required="en"`，而 `examples/task.md` 用中文提示“统一成中文”。

## 3. 输出

所有路径使用平台绝对路径。运行时产物可以包含 PNG；提交包本身只收文本文件。

### 图稿

- `base_svg` 模式：`/app/output/figures/<figure_id>.svg`（手术式替换目标 `<text>` 节点）+ 同名 `.png` 预览；
- `spec` 模式：按声明坐标重建 SVG + PNG 预览；
- `base_png` 模式：只输出 `/app/output/figures/<figure_id>.png`，不声称矢量可编辑。

### 审计与报告

- `/app/output/result.json`：平台元数据，必须含 `case_id`；
- `/app/output/label_checklist.json`：逐条“原文 → 修正后 → 依据”；
- `/app/output/label_checklist.md`：可读版核对表；
- `/app/output/typography_report.json`：换行、缩字号、溢出与配置阈值；
- `/app/output/language_report.json`：语言策略、逐图合规与陷阱规避记录。

### `result.json` 字段

通用骨架与平台契约一致：

```json
{
  "case_id": "案例 case_id，原样回填",
  "status": "ok | partial | failed",
  "summary": "一句话结论",
  "main_result": {
    "figures_total": 0,
    "figures": [],
    "labels_total": 0,
    "labels_corrected": 0,
    "labels_untranslated": 0,
    "language": {
      "mode": "zh | en | bilingual | preserve",
      "source": "决策来源字段",
      "compliance": {},
      "trap_avoided": false
    },
    "checklist_files": [],
    "typography_report": "/app/output/typography_report.json",
    "unsupported_or_skipped": 0,
    "warnings": [],
    "warnings_by_code": {},
    "output_contract": {}
  },
  "evidence": [],
  "artifacts": [],
  "rules_applied": [],
  "uncertainty": [],
  "changes": []
}
```

`status` 必须诚实：全部目标标签成功排版且图形守恒为 `ok`；部分成功或存在硬告警为 `partial`；输入不可解析或核心流程失败为 `failed`。不得用 `ok` 掩盖未匹配、溢出、限定语丢失或图形结构变化。

## 4. 执行步骤

### 步骤 1：读取并校验输入

1. 读取 `/input/case.json`，失败时写出 `status: failed` 的 `result.json`，不得 traceback。
2. 读取 `/input/task.md`；文件不存在不影响运行。
3. 从 `case` 中解析 `case_id`、图列表、标签列表、案例修正表和语言要求。
4. 若没有任何图，写 `no_figure` 告警并输出 `partial`，不伪造图稿。

证据落点：`result.json.main_result.figures_total`、`warnings`。

### 步骤 2：确定语言策略

按“语言优先级”确定全局模式；逐图检查 `figures[].language` 覆盖。记录决策来源、案例字段与 `task.md` 措辞是否冲突。

判定规则：

- 案例明确要求 `en`：即使 `task.md` 是中文，也输出英文；
- 案例明确要求 `zh`：输出中文；
- 案例明确要求 `bilingual`：中文在上、英文在下；
- 案例未指定且标签已有目标译文：按案例全局语言或原文语言，不自行补译；
- 目标译文缺失：保留原文，置 `untranslated`，不编造。

证据落点：`/app/output/language_report.json`、结果中的 `trap_avoided`。

### 步骤 3：应用文字修正

优先级固定为：

1. 标签级 `labels[].corrected`；
2. 案例级 `correction_table` / `corrections`；
3. `templates/label_rules.json` 的内置缺陷规则；
4. 都不命中时保持原文。

内置规则只处理明确的缺陷写法，例如 `+-` → `±`、`ohm` → `Ω`、`umol/L` → `μmol/L`、`25℃` → `25 °C`、`5x10-3` → `5 × 10⁻³`，以及数值与单位之间的规范空格。规则不重写科学语义，不把 `CO2` 这类化学式中的数字改成上标，也不改案例未列出的单位。

每条修正都写入核对表，包含 `change_type`、`status`、`basis` 和可读的 `basis_detail`。

证据落点：`/app/output/label_checklist.json`。

### 步骤 4：排版与避让

按 `templates/typography.json` 的字号阶梯、换行与避让参数处理：

1. 用真实字体测量文本宽度；字体不可用时退化为字符类别估算，并在 `uncertainty` 记录；
2. 长文本先换行，禁止把“数值+单位”“±区间”“括号内容”“n=3”等不可拆单元拆散；
3. 仍放不下时按 `min_scale` 缩小字号，绝不截断；
4. 与其它标签重叠时，在 `max_shift` 内沿远离冲突源的方向平移；
5. 与受保护图形冲突时，尽量避让；若标签原位置本来就在受保护图形内，按作者原有排版记录为信息，不误报为缺陷；
6. 双语标签按中文在上、英文在下行排布，共用同一字号并保持行距。

证据落点：`typography_report.json` 的 `labels_wrapped`、`labels_size_reduced`、`labels_overflow`、`no_truncation`。

### 步骤 5：按底图模式交付

- `base_svg`：只替换匹配到的目标 `<text>` 节点，保留原属性；`rotate` 等定位变换不覆盖。替换后用非文本图元序列化哈希验证图形守恒。
- `spec`：按声明的图形坐标重建；不支持的图元记入 `unsupported`，不静默画错。
- `base_png`：用周边背景色探测擦除原文字，再重绘修正文字；只输出 PNG，不生成假 SVG。

任一行在 SVG 中匹配失败时，不强行插入新节点；保留该标签原文并写 `match_failed`。

证据落点：`figures[].mode`、`graphics_preserved`、`unmatched_labels`。

### 步骤 6：复核并写结果

1. 逐图检查实际输出语言集合是否等于要求集合；
2. 检查限定语守恒：数值、单位维度签名、括号内容、统计/条件用语不得在修正中丢失；
3. 汇总图稿、核对表、报告与告警；
4. 原子写出 `result.json`，再写报告文件；
5. 任何异常都降级为 `failed` 或 `partial`，不中断为 traceback。

## 5. 判定规则

| 判定项 | 通过条件 | 未通过处置 |
|---|---|---|
| 语言版本 | 每张图实际语言集合与案例要求一致 | 保持案例要求；提示词语言冲突记 `trap_avoided` |
| 文字准确 | 案例表优先；内置规则只改明确缺陷 | 不命中不改；不得改科学语义 |
| 限定语完整 | 数值、单位、条件、括号内容未丢失 | 保留原文并写 `qualifier_lost` |
| 长标签 | 只换行或缩字号，无截断 | 溢出时 `partial`，不截字 |
| 避让 | 不新增与其它标签或关键图形的重叠 | `max_shift` 内平移；否则告警 |
| 图形守恒 | 非目标图元序列化哈希不变 | `partial` 并写结构差异 |
| 双语 | 中文在上、英文在下，共用字号 | 缺译文标 `untranslated`，不自译 |
| 结果诚实 | `status` 与告警、限制一致 | 不把部分成功写成 `ok` |

## 6. 异常处理

| 情况 | 降级路径 | `status` |
|---|---|---|
| `/input/case.json` 缺失或不是合法 JSON | 写 `failed` 的 `result.json`，附错误类型与阶段 | `failed` |
| 没有 `figures` 或图为空 | 写 `no_figure` / `no_labels` 告警，输出空结果 | `partial` |
| 标签匹配不到 SVG 文本节点 | 保留原节点，不插入新节点，写 `match_failed` | `partial` |
| 目标语言译文缺失 | 保留原文，标签状态 `untranslated`，不自译 | `partial` |
| 字体缺失或覆盖不足 | 探测回退；度量退化为估算并写 `uncertainty` | 按其余结果判定 |
| 长标签最小字号仍溢出 | 不截断，写 `text_overflow` | `partial` |
| 平移上限内无法避让 | 保留当前位置并写 `overlap_unresolved` | `partial` |
| 限定语在修正中丢失 | 保留原文并写 `qualifier_lost` | `partial` |
| 非文本图元发生变化 | 记录哈希差异，提示人工检查 | `partial` |
| PNG 预览渲染失败 | SVG 仍正常交付，写明仅缺预览 | 不因此判 `failed` |
| `base_png` 背景复杂无法可靠擦除 | 跳过该标签补丁并写 `patch_skipped` | `partial` |
| 预算或时间不足 | 优先完成可验证部分，诚实写未完成范围 | `partial` |

## 7. 自查清单

提交或运行前逐项确认：

- [ ] 已读取 `/input/case.json`，未假设案例内容；
- [ ] 语言决策只来自案例字段或明确措辞，未用提问语言推断；
- [ ] `case.language.required` 与 `task.md` 中文提示冲突时，已输出案例要求版本；
- [ ] 案例修正表优先级高于内置规则；
- [ ] 每条标签都有原文、修正后文本和依据；
- [ ] 未翻译项标记为 `untranslated`，没有自造译文；
- [ ] 长标签只换行或缩字号，没有截断；
- [ ] 数值、单位、条件、括号内容和 `±` 区间未丢失；
- [ ] 非目标图元哈希与原文一致；
- [ ] 颜色、箭头、标记、坐标线和对象关系未改变；
- [ ] `result.json` 含 `case_id` 与平台要求的全部字段；
- [ ] `status` 与实际完成范围一致；
- [ ] 所有运行产物路径都在 `/app/output/`；
- [ ] 提交包只含文本文件，没有字体、图片、压缩包等二进制文件。

## 8. 版本与依赖

- Skill 名称：`f2630d48-label-typeset`；
- 入口脚本：`scripts/fix_labels.py`；
- 排版真值：`templates/typography.json`；
- 文字规则：`templates/label_rules.json`；
- 语言策略：`scripts/language_policy.py`；
- 平台兜底：`scripts/run_guard.py`（任何异常都写出 `result.json`）；
- Python：3.10 或更高；
- 依赖：标准库；Pillow 可选，用于真实字体测量与 PNG 预览；
- 字体：不打包字体，只按候选路径探测；找不到时降级并记录；
- 运行预算：64 次模型请求、900 秒、单次响应含推理不超过 16384 tokens；
- 判分：外部 Harbor 验证器。

### 本地调用

平台命令：

```bash
python /skills/weekly-skill/scripts/fix_labels.py \
  --input /input/case.json \
  --out /app/output
```

本地模拟平台：

```powershell
python scripts\fix_labels.py --input examples\example_case.json --out _selftest\output
```

可选参数：

```text
--task <task.md>       语言提示文件
--lang zh|en|bilingual 显式覆盖语言版本
--figures fig1 fig2    只处理指定图
--rules <json>        自定义文字规则
--typo <json>         自定义排版配置
--dry-run             只计算方案，不落盘图稿
```

示例位于 `examples/example_case.json` 与 `examples/task.md`，仅用于说明调用方式，不代表正式评测结果。
