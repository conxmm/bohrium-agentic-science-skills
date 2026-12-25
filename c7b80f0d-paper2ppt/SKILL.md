---
name: academic-paper-to-ppt
description: Turns a research paper into a presentation deck built around one claim per slide — rewrites the paper into a problem-method-results-limits narrative, sets a page budget from the audience and speaking time, traces every number and figure on every slide back to a specific paper figure, table or sentence, generates speaker notes that state the conditions behind each claim, and emits an editable pptx together with a page-level evidence map. Use when the user has a paper and needs a talk, or needs to know whether a deck actually says what the paper says.
---

# 论文 → 学术演示稿

## 1. 这个技能解决什么问题

把论文变成 PPT，最容易的失败方式不是排版难看，而是**稿子说了论文没说的话**：
数字被四舍五入、图注张冠李戴、结论少了限定条件、引用指向不存在的图。
听众里只要有一个读过原文的人，这类问题就会当场暴露。

所以本技能把"可追溯"当成第一目标，而不是把"好看"当第一目标：

- **页面预算是算出来的，不是拍的。** 听众与时长决定页数，规则写成表。
- **一页一个论点。** 每页标题就是一个可反驳的判断句，不是话题词。
- **每个数字都有出处。** 每页带定位（图号 / 表号 / 行号），
  产出 `evidence_map.json/csv/md` 三级证据图。
- **备注讲条件，不讲正文。** 备注不复述页面文字，只写"什么条件下成立、
  被问什么、边界在哪"。
- **拿不到原图就不画假图。** 插"证据卡"（图注 + 定位 + 明确未重绘），
  绝不画一条看起来像数据的曲线。

## 2. 运行方式

```bash
python3 scripts/paper2ppt.py --input /input/case.json --out /app/output
```

`case.json` 可用字段：

| 字段 | 作用 | 缺省行为 |
|---|---|---|
| `case_id` | 结果标识 | `unknown` |
| `paper` / `paper_path` / `material` | 论文路径（.md/.txt/.docx/.pdf） | 输入目录里唯一的文稿 |
| `audience` | `advisor`/`peer`/`expert`/`reviewer`/`general` | `peer` |
| `minutes` | 讲多久（决定页数预算） | 12 |
| `language` | `zh` / `en` | `zh` |
| `outline` | 直接给定大纲（跳过自动规划） | 无 |
| `output_contract` | 输出字段清单，形状任意 | 空 |

命令行覆盖：`--input`、`--out`、`--work`、`--no-preview`。

## 3. 输出

| 文件 | 内容 |
|---|---|
| `academic_deck.pptx` | 可编辑交付文件 |
| `evidence_map.json` | 逐页证据：本页每个数字/图/引文 → 论文中的位置 |
| `evidence_map.csv` | 同上，便于用表格软件筛 |
| `evidence_map.md` | 同上，人读版 |
| `audit.json` | 整册审计（溢出/字号/长标题/图片比例/版式一致性/引用可解析） |
| `figures/` | 证据卡图片（原图不可得时） |
| `preview/*.png` | 页面预览 |
| `result.json` | 契约要求的结构化结果 |

## 4. 页面预算规则

规则表在 `scripts/slidekit/narrative.py`，是可审查的常量而非散落的 if：

| 听众 | 每分钟页数 | 每页 bullet 上限 | 结果页上限 |
|---|---|---|---|
| `advisor` | 0.75 | 4 | 4 |
| `peer` | 0.85 | 4 | 4 |
| `expert` | 0.95 | 5 | 4 |
| `reviewer` | 0.60 | 3 | 4 |
| `general` | 0.50 | 3 | 4 |

12 分钟 peer 听众 → 10 页左右（含封面与结论页）。
每次预算决策（用了哪条规则、为什么删掉某张图）都写进 `main_result.decisions`，
不是事后解释。

## 5. 可追溯怎么做

1. `paperparse.extract_figures()` 抽图注（含跨行续行），
   `associate_tables()` 把每个表号绑定到**它自己那段**的管道表
   （按图注行号区间绑定，绝不取"第一张表"）。
2. 每页生成时记录 `sources: [{"kind": "figure"|"table"|"sentence",
   "label": "Fig. 2", "line": 76}]`。
3. `_write_evidence_map()` 汇总成三级证据图。
4. `audit.check_citation_refs()` 复查：页面上出现的每个
   `Fig. N` / `Table N` 引用都必须能在论文里解析到；
   解析不到就报违规，不会静默放过。

## 6. 不编造的三种情形

| 情形 | 做法 | 记录位置 |
|---|---|---|
| 论文原图文件拿不到（纯文本输入） | 插"证据卡"：图注 + 定位 + `SOURCE FIGURE NOT AVAILABLE IN TEXT INPUT`，按图槽比例排版 | `evidence_map.json` 的 `kind: evidence_card` |
| 某个数字只在文字里出现、没有图 | 引用那一句 + 行号 | `sources[].kind: sentence` |
| 论文里没有的结论 | 不写。缺哪一段就留空并在 `uncertainty` 声明 | `uncertainty` |

## 7. 已知限制

- **预览可能是近似的。** 环境无 LibreOffice / office-renderer 时，
  预览由 python-pptx 读回坐标 + Pillow 重绘，用于核对位置/层级/溢出/页序，
  **不能替代真实渲染**，此情形在 `uncertainty` 与 `artifacts.note` 双处声明。
- **PDF 文本抽取是纯文本级的。** 版式复杂（双栏、图内文字）时可能乱序，
  抽取失败会明确报错而不是猜。
- **字体度量依赖本机字体。** 无中文字体时退化为 em 估算并声明。
- **不做内容之外的演绎。** 论文没说的结论不会出现；
  论文说得含糊的地方，稿子里也含糊，并把含糊点写进 `uncertainty`。
