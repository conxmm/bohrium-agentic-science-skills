# SUBMISSION：论文 → 学术演示稿

## 好任务

把论文变成一份讲得完、站得住的稿子，难点从来不是排版，而是**稿子会不会
说出论文没说的话**。这道题的判断标准可以落到五件客观可查的事上：

- **叙事是有骨架的。** 问题 → 方法 → 结果 → 限制，缺一段就讲不清楚。
  从论文里抽出这四段，而不是按章节顺序照抄目录。
- **页数是被算出来的。** 12 分钟给 peer 听众讲多少页，和 40 分钟给评审讲
  多少页，答案不是一个数。听众与时长必须真的决定页数预算。
- **一页一个主张。** 每页标题是一个可反驳的判断句，不是"实验结果"
  这种话题词。一页塞两个论点，听众一个都记不住。
- **每个数字都能翻回去。** 数字、图号、引文必须能在论文里定位到
  **具体哪张图、哪张表、哪一句**。印象式四舍五入、图注张冠李戴、
  引用不存在的图，是这类任务最典型也最致命的错误。
- **不许画假图。** 拿不到论文原图时，宁可放"证据卡"（图注 + 定位 +
  明确说明未重绘），也不能画一条看起来像数据的曲线。

所以好坏的锚点不是"PPT 好不好看"，而是：**能不能证明页数预算是有依据的、
每个数字都有出处、不能写的地方没写**。这三件事本技能都用可跑的程序回答。

## 好作品

### 做了什么

入口 `scripts/paper2ppt.py --input --out`，14 个可单独测试的模块。
核心不是"把论文切块贴到幻灯片上"，而是四件互相咬合的事：

**1. 叙事骨架（问题–方法–结果–限制）。**
`narrative.build_plan()` 从论文抽四段主线。论文若缺某段（比如没有"限制"），
不会编造，而是记进 `backbone_missing` 并降级说明 —— 实测正常论文上
`backbone_missing = []`，缺段情形也有明确路径。

**2. 页面预算是算出来的。**
规则表 `MINUTES_PER_SLIDE` / `BULLET_CAP` / `MAX_RESULT_PAGES` 是可审查的
常量，不是散落的 if：

| 听众 | 每分钟页数 | bullet 上限 |
|---|---|---|
| `advisor` | 0.75 | 4 |
| `peer` | 0.85 | 4 |
| `expert` | 0.95 | 5 |
| `reviewer` | 0.60 | 3 |
| `general` | 0.50 | 3 |

每一次取舍（为什么删这张图、为什么压这页）都写进
`main_result.narrative_decisions`，不是事后解释。

**3. 三级证据图。**
`evidence_map.json` / `.csv` / `.md` 记录每页每个数字、图、引文的来源与
行号。图注抽取会吸收跨行续行（否则图注被截断成 "…over [L76]"）；
表号绑定按**图注行号区间**绑定到它自己那段（`table 1 → L85`、
`table 2 → L93`），绝不取"第一张表" —— 这是最容易写错的地方。
最后 `audit.check_citation_refs()` 复查：页面上每个 `Fig. N` / `Table N`
都必须能在论文里解析到，解析不到就报违规。

**4. 不编造的硬约束。**

| 情形 | 做法 |
|---|---|
| 原图不可得（纯文本输入） | 插"证据卡"，按图槽比例排版（实测 1600×622px），卡上写明 `SOURCE FIGURE NOT AVAILABLE IN TEXT INPUT` |
| 数字只在文字里出现 | 引用那一句 + 行号 |
| 论文里没有的结论 | 不写，缺口进 `uncertainty` |

### 关键设计取舍

| 取舍 | 选择 | 理由 |
|---|---|---|
| 拿不到原图 | 放证据卡，不重绘 | 重绘一条"看起来像数据"的曲线是最坏的作弊，比留白严重得多 |
| 表号绑定 | 按图注行号区间绑定 | 早先按"第一张表"取，导致 Table 2 页显示 Table 1 的数据 |
| 论文缺某段骨架 | 记 `backbone_missing`，不编 | 缺"限制"段时编一段最像"坦白"，其实是最危险的编造 |
| 模板 | 文本规格 `deck_spec.py` + 运行时构建 | 提交包只允许文本文件，且约束可审查、可断言 |
| 预览 | 无 LibreOffice 时近似预览并声明 | 假称真实渲染是最不该犯的诚实性错误 |
| 备注 | 与页面文字**分离**生成，用 4-gram 重叠检测 | 备注复述页面文字等于没有提词；上台就变成念稿 |

### 交付物

```
SKILL.md                    技能说明（8 节骨架）
SUBMISSION.md               本文件
GITHUB_URL.txt              仓库地址
scripts/paper2ppt.py        入口（--input/--out）
scripts/slidekit/           14 个模块：narrative / paperparse / figures /
                            evidence / audit / master / metrics / render /
                            assemble / notes / deckbuild / footers /
                            caseio / deckbuild
templates/deck_spec.py      模板规格（唯一真源）
examples/README.md          调用示例与核对清单
_selftest/                  自测夹具与 35 项断言（不提交）
```

## 好效果

以下是**本机真实执行**的结果，不是设计意图。

### 自测通过情况

`python _selftest/run_selftest.py` → **35/35 通过**。

断言覆盖：正常流程、缺 case.json、空论文、不支持的扩展名、
强制无字体、坏 JSON 六类场景。

### 实跑输出（合成夹具论文 → 9 页稿）

```
status           ok
slide_count      9
backbone_missing []
audit            8/8 全过
  text_overflow      overflow_count 0（font-metric，Pillow FreeType 逐字形 advance）
  font_ladder        violation_count 0，实际用到 11/15/34pt 三档
  long_titles        pass
  picture_aspect     pass
  layout_consistency pass
  empty_text         count 0
  slide_count        pass
  citation_refs      pass
inheritance      all_inherited = true（每页都挂在真实版式上）
render.fidelity  approx（本机无 LibreOffice，已声明）
```

图注与表格绑定（可追溯的核心，实测值）：

```
table 1 → L85，4 列 × 3 行
table 2 → L93，3 列 × 4 行   ← 按图注区间绑定，未串到 Table 1
Fig. 2 / Fig. 3 → evidence_2.png / evidence_3.png，1600×622px
                    note: 原图不可得：只呈现图注与定位，未生成任何伪造图形
```

### 踩到并修掉的真实 bug（都是跑出来才发现的）

1. **整篇论文挤成一段。** Markdown 的 `#` 标题没被识别，`split_sections`
   全文只切出一个 section，结果只有 6 页且缺方法/结论骨架。
   修法：匹配标题前先剥掉 `#` 与列表前缀；修完变成 9 页，
   `backbone_missing` 归零。
2. **`fit_font_size` 永远降不到最小档。** 用了
   `range(start_index, len(ladder)-1, -1)`，最后一档取不到，
   于是"框高 293pt、内容只要 13.4pt"却报 `fits=False`。
   修法：夹住起点 + `range(start_index, -1, -1)`。
3. **`bullet` 是布尔值导致崩。** `estimate_block_height_pt` 里
   `"• " + bullet` 抛 `TypeError: unsupported operand type(s) for +: 'bool' and 'str'`。
   修法：`bullet is True` 时按层级生成 "• " / "– "。
4. **第 4 页（Fig. 2）渲染成空白。** `render.py` 只处理
   `shape_type == 13`。修法：对任意形状先试 `sh.image.blob`，
   再按形状框等比内贴。
5. **证据卡难看且图注被截断。** 图注截到 "…over [L76]"，
   卡片还被信箱化。修法：图注吸收跨行续行（上限 360 字）+ 按图槽
   真实宽高比生成卡片（1600×622）。
6. **Table 2 页显示的是 Table 1 的数据。** `table_is_numeric`
   不认 `38%` 这种格式，回退到"第一张表"。修法：修正则，
   并加 `associate_tables` 按行号区间绑定。
7. **契约字段全是 "missing"。** `output_contract` 声明了但
   计算值没映射到顶层。修法：`attach_contract(source=main_result)`
   从已算出的结果回填，`ratio` 实测 1.0。
8. **封面副标题不显示。** `_subtitle` 生成了但没渲染。
   修法：`assemble.py` 补副标题槽填充。

### 没做到 / 需要注意

- **预览不是真实渲染。** 本机无 LibreOffice / office-renderer，
  `render.fidelity = approx`：预览由 python-pptx 读回坐标 + Pillow
  重绘，用于核对位置/层级/溢出/页序，**不能替代真实渲染**；
  此情形在 `uncertainty` 与 `artifacts.note` 双处声明。
  真实排版需在装有 Office 的机器上复核。
- **备注"不复述正文"的检测项未全绿。** 实跑 `avg_overlap = 0.383`、
  `all_have_notes = true`，但 `all_not_repeating = false` ——
  第 4/5/6 页备注与页面的 4-gram 重叠达 0.89–0.94，说明这三页备注
  仍在复述页面文字。这是**已发现的真实缺陷**，修法在
  `scripts/slidekit/notes.py` 的 `compose_notes()`（重写时不应引用
  claim/emphasis 原文），尚未完成修复。这里如实列出，不当作已解决。
- **PDF 文本抽取是纯文本级的。** 双栏、图内文字可能乱序；
  抽取失败会明确报错而不是猜。
- **字体度量依赖本机字体。** 无中文字体时退化为 em 估算并声明（已自测）。
- **合成夹具。** `_selftest/sample_paper.md` 是为验证流水线构造的合成论文，
  标题里明写 `SYNTHETIC`，不代表任何真实研究结论。
