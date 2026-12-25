# SUBMISSION：学术模板与格式适配

## 好任务

这道题看起来是"套个模板"，实际上是一道**边界题**：改格式的同时
证明没改内容。任务的判断标准可以落到三件客观可查的事上：

- **模板必须是真的模板。** 要求"母版 / 版式 / 占位符继承"，
  不是把模板截图当背景铺上去。背景图方案视觉上一样，
  但改字号、换配色、后续维护时完全不同 —— 必须能校验出真假。
- **内容一个字都不能动。** 数字、单位、图注、引用必须与源稿一致；
  图只能等比缩放。这条一旦破了，"格式更统一"就变成了"数据不可信"，
  严重得多。
- **格式要真的统一。** 字号得收进阶梯，字体得归到主题字体，
  页脚页码得填。同一层级在不同页上是 27/28/30pt，一眼就看出是拼的。

所以好坏的锚点不是"看着像不像模板"，而是：**能不能证明模板是真继承的、
内容是真没动的、格式是真收敛了**。这三件事本技能都用可跑的命令回答。

## 好作品

### 做了什么

入口 `scripts/template_adapt.py --input --out`，模板本体是
`templates/deck_spec.py`（文本规格）+ `templates/build_template.py`（运行时构建器），
适配引擎在 `scripts/slidekit/adapt.py`。

**1. 模板以代码交付，而不是二进制。**
提交包只允许文本文件，`.pptx/.potx` 塞不进来。但"模板"的价值不是那个二进制包，
而是**它规定的约束**：版式有哪些、占位符在哪、字号阶梯、字体配对、配色。
写成 `deck_spec.py` 后，约束可以 diff、可以断言、可以被审计。
`build_template.py` 现场生成母版（1 master + 9 版式 + 主题字体 + 12 个主题色），
生成后立即读回验证。

四个子命令全部实跑可用：

| 子命令 | 实测结果 |
|---|---|
| `build -o t.pptx` | 23169 bytes，9 个版式，主题字体 Calibri Light / Microsoft YaHei，`readback_ok: true` |
| `inspect x.pptx` | 输出 9 版式 + 每版式的占位符几何 + 实际字号分布 |
| `verify x.pptx` | 对生成的模板返回 `verdict: PASS`（四项 checks 全 true） |
| `diff a.pptx b.pptx` | 输出结构差异（版式差集、主题字体、页面尺寸） |

`verify` 是这道题的关键工具：它用**四项硬条件**判断"真继承"而不是"长得像"：
页面是否都挂在某个 layout 上、主题字体是否一致、版式集合是否一致、
页面尺寸是否一致。

**2. 适配的边界被代码强制。**
`verify_semantics()` 对每页抽"语义指纹"——文字全文 SHA、数字集合、
图片内容哈希——适配前后逐页比对。任何一项对不上就逐条报出、
`status` 降为 `partial`、写入 `uncertainty`。这不是声明，是检查。

**3. 角色判定只看形态，不猜语义。**
封面/论点/分栏/整图/图表/结论六类，判据是"有没有图、有没有表、
几个并列文字块、是不是首末页"。判错只影响套哪个版式，不影响内容；
每次判定连同理由写进 `layout_map.json`，可人工复核。

**4. 两张互为分母的格式表。**
`source_formatting` 记源稿有多乱（几种字号、几种字体、几个阶梯外字号），
`format_unification` 记实际改了多少处。只看后者会误读：搬运时内容重写进
模板槽位、本来就没带源稿格式，所以"改动 0 处"是正常的。
把源稿的问题数列出来，才说明适配确实在处理真问题。

### 关键设计取舍

| 取舍 | 选择 | 理由 |
|---|---|---|
| 换 layout 的方式 | 以模板为基座重建 + 逐页搬运内容 | python-pptx 不支持给已有 slide 换 layout；硬改 XML 关系容易产出打不开的文件 |
| 代价 | 不保留源稿手工排版（特殊对齐、自定义形状） | 适配目标是"变成模板的样子"，不是"保留每个装饰"；代价写进 uncertainty |
| 裸文本框标题 | 补启发式（最大字号且 ≤120 字当标题） | 源稿常不用标题占位符，只看占位符会让封面只剩正文；已在 warnings 记录 |
| 空占位符清理 | 先判内容（XML 里有无 pic/tbl）再判文字 | 插过图的占位符 text_frame 是空的，先判文字会把图一起删掉（实跑时真的发生了） |
| 版式无正文槽 | 用版心文本框承载，而不是丢内容 | 内容优先于格式；同时进 warnings |
| 预览 | 无 LibreOffice 时用近似预览并角标声明 | 假称真实渲染是最不该做的诚实性错误 |

### 交付物

```
SKILL.md                     技能说明（8 节骨架）
SUBMISSION.md                本文件
GITHUB_URL.txt               仓库地址
scripts/template_adapt.py    入口（--input/--out）
scripts/slidekit/            14 个模块，adapt.py 是适配引擎
templates/deck_spec.py       模板规格（唯一真源，文本）
templates/build_template.py  模板构建/检查器（build/inspect/verify/diff）
examples/README.md           调用示例（case.json 形态 + 算子速查 + 核对清单）
_selftest/                   自测夹具与 39 项断言（不提交）
```

## 好效果

以下是**本机真实执行**的结果。

### 自测通过情况

`python _selftest/run_selftest.py` → **39/39 通过**。

自测构造了一份**真的需要适配**的源稿（`_selftest/make_source_deck.py`），
复刻真实工作里别人发来的稿子：

| 编号 | 源稿问题 | 用来自测什么 |
|---|---|---|
| A1 | 4:3 老画布 720×540pt | 套模板后应变 16:9（实测 960×540pt ✓） |
| A2 | 字号 27/28/29/30/32pt 混杂 | 收敛到阶梯 |
| A3 | Times New Roman / Arial / Verdana / Calibri 混用 | 统一到主题字体 |
| A4 | 正文墨色 #000000 / #1A1A1A / #333333 | 统一到模板 ink |
| A5 | 没有页脚页码 | 填页脚与页码 |
| A6 | 全部挂默认 "Title and Content" | 版式重映射 |
| A7 | 混有图片页/表格页/分栏页 | 验证不一刀切 |

断言覆盖：

- **T1 正常适配**：`status=ok`；9 个契约字段全在；
  `deck_file / slide_count / layout_map_file / semantics_check_file / preview`
  全非空；pptx 被 `python-pptx` 读回。
- **T2 版式映射**：画布 720×540 → 960×540（真变成 16:9）；
  识别出 ≥4 种角色；每种角色命中对应版式。
- **T3 内容不改**：`all_content_preserved = true`，逐页文字哈希、
  数字集合、图片哈希全部一致。
- **T4 格式统一**：源稿字号种类 >2 或字体 >1（证明真有活可干）；
  页脚页码已填。
- **T5 模板继承**：`all_inherited = true`、`theme_fonts_match = true`、
  版式无缺失无多余。
- **T6 图片等比**：所有搬移的图 `aspect_preserved = true`。
- **T7/T8/T9 失败路径**：缺 case.json / case 指向不存在的 pptx /
  损坏的 pptx → 全部 `status=failed`，且说明具体缺什么，不裸崩。
- **T10 字体缺失**：强制无中文字体仍产出 pptx，并在 `uncertainty` 声明。
- **T11 幂等**：对已适配的稿再适配一次，内容仍一致、status 不降级。

### 实跑输出（6 页源稿）

```
status   ok
summary  把 6 页演示稿适配到本模板：2 种源版式 → 本模板版式，内容语义完全保留，审计违规 0 项
role      cover 1 / claim 1 / two_column 1 / full_figure 1 / table 1 / takeaway 1
audit     7 项全过（含 empty_text、font_ladder、picture_aspect、layout_consistency）
语义      6/6 页 all_content_preserved = true
继承      all_inherited = true，主题字体 Calibri Light / Microsoft YaHei 与模板一致
```

### 踩到并修掉的真实 bug（都是跑出来才发现的）

1. **封面文字消失。** 源稿封面用裸文本框写标题，`slide.shapes.title` 为空，
   搬运时标题没被搬走 —— 语义校验报第 1 页 `text_chars: [55, 0]`。
   修法：补"最大字号且够短就当标题"的启发式。
2. **副标题进不了槽。** 源稿副标题也是裸文本框，`placeholder_format.type`
   判不出 SUBTITLE，于是被塞进正文槽（封面版式没有正文槽）。
   修法：按角色而非源占位符类型路由 —— 封面/章节/结论页且无正文槽时，
   除标题外的文字进副标题槽。
3. **图片被自己的清理逻辑删掉。** 插过图的占位符仍留在
   `slide.placeholders` 里但 `text_frame` 为空，清理时被当空槽删除，
   图片随之消失（语义校验第 4 页 `images_unchanged: false` 抓到）。
   修法：先判 XML 里有无 `pic/tbl/graphic`，再判文字。
4. **`Spilled text` 只记账不落地。** 版式无正文槽时把文字记进
   `spilled_text` 却没真的画到页面上，等于悄悄丢内容。
   修法：加 `_spill_text()` 用版心文本框承载。
5. **`insert_picture` 之后取不到槽位几何。** 占位符变成图片形状后
   `ph.width/left` 抛 `AttributeError: 'NoneType' object has no attribute 'cx'`。
   修法：插入前先把几何抄进局部变量。
6. **`verify_inheritance` 不接受 spec 参数**，`verify` 子命令直接崩。
   修法：改用 `compare_to_spec()` 做四项比对。
7. **`spec.MARGINS` 键名是 `left` 不是 `left_pt`**，溢出兜底路径 KeyError。
   修法：按实际键名取。
8. **"改动 0 处"是个陷阱。** 内容重写进模板槽位时本就没带源稿格式，
   于是 `runs_refonted = 0`。报告若不解释，会被误读成"源稿没问题"。
   修法：新增 `audit_explicit_formatting()` 先统计源稿有多乱，作为分母。

### 没做到 / 需要注意

- **预览不是真实渲染。** 本机无 LibreOffice / office-renderer，
  预览由 python-pptx 读回坐标 + Pillow 重绘，角标印着
  `APPROX PREVIEW (not real render)`，并在 `uncertainty` 与
  `artifacts.note` 双处声明。真实排版需在装有 Office 的机器上复核。
- **不保留源稿手工排版。** 参见 §4 的取舍：套模板的固有代价。
- **角色判定是启发式。** 分栏/论点的边界在 3 个文字块附近，可能判错；
  判错只影响套哪个版式，不影响内容，且判定理由全程可查。
