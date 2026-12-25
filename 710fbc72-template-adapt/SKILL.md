---
name: academic-template-adaptation
description: Fits an existing presentation deck onto a house academic master template — rebuilds each slide on the template's real layouts, unifies theme fonts, snaps text sizes onto a fixed size ladder, normalises body ink colour, fills footers and page numbers, and proportionally rescales figures, all while leaving slide text, numbers, captions and images byte-for-byte unchanged. Use when a deck exists but does not follow the required template, or when several decks must be made visually consistent with each other.
---

# 学术模板与格式适配

## 1. 这个技能解决什么问题

"套一下模板"听起来是三分钟的活，实际做起来总会卡在同一个地方：
**你必须在改完之后证明你没改内容。** 一旦某页的数字被搬错、图被拉变形、
图注和正文对不上，稿子就从"格式不统一"变成"数据不可信"，
后者严重得多。

所以本技能的边界写死在第一行：

> **只改结构与格式，不改内容语义。**
> 文字、数字、单位、图注一字不动；图片只等比缩放，绝不拉伸、裁切或重绘。

这条边界不是靠自律保证的 —— 适配结束后会逐页比对"语义指纹"
（文字全文哈希、数字集合、图片内容哈希），对不上就立刻报出来，
并把 `status` 降为 `partial`。检查代码在 `scripts/slidekit/adapt.py` 的
`verify_semantics()`。

## 2. 运行方式

```bash
python3 scripts/template_adapt.py --input /input/case.json --out /app/output
```

`case.json` 可用字段：

| 字段 | 作用 | 缺省行为 |
|---|---|---|
| `case_id` | 结果标识 | `unknown` |
| `deck` / `pptx` / `source_deck` / `input_deck` | 待适配 pptx 路径 | 输入目录里唯一的 pptx |
| `deck_title` | 写进页脚的标题 | 空（只填页码与日期） |
| `output_contract` | 输出字段清单，形状任意 | 空 |

命令行覆盖：`--deck`（直接指定文件）、`--no-fonts`、`--no-ladder`、
`--no-colors`、`--strict`（语义有差异时以非零码退出）。

**找不到待适配稿时不会静默成功**：写出 `status: "failed"` 的 result.json，
说明"没有找到 pptx"，而不是生成一份空白演示稿冒充结果。

## 3. 模板为什么以代码交付

提交包只允许文本文件，`.pptx` / `.potx` 是二进制，塞不进仓库。
但"模板"真正的价值不是那个二进制包，而是**它规定的约束**：
版式有哪些、占位符在哪、字号阶梯怎么排、字体怎么配、颜色怎么定。

这些写在 `templates/deck_spec.py`（唯一真源），由
`templates/build_template.py` 在运行时现场生成母版 pptx。
好处是约束可以 diff、可以断言、可以被审计 —— 二进制模板做不到这些。

`build_template.py` 有四个子命令，都实际可用：

| 子命令 | 作用 |
|---|---|
| `build -o out.pptx` | 从 spec 生成母版（1 个 master + 9 个版式 + 主题字体 + 主题配色），生成后立即读回验证 |
| `inspect x.pptx` | 读任意 pptx，报告版式清单、占位符几何、实际字号分布、阶梯外字号 |
| `verify x.pptx` | 校验 deck 是否**真的**继承本模板：页面挂版式、主题字体、版式集合、页面尺寸四项全过才 PASS |
| `diff a.pptx b.pptx` | 对比两份 pptx 的模板结构，输出可读差异 |

`verify` 存在的理由：一份 deck "看起来一样"和"真的继承模板"是两回事。
用图片当背景拼出来的页打印效果相同，但改字号、换配色时完全不同 ——
四要素校验能把这种情况识别出来。

## 4. 适配流程

```
源 pptx ──▶ ① 逐页判定内容角色
        ──▶ ② 映射到本模板对应版式
        ──▶ ③ 只搬内容（文字/图/表），不搬格式
        ──▶ ④ 统一字体 / 收敛字号 / 归一墨色 / 填页脚
        ──▶ ⑤ 语义指纹比对 + 整册审计
        ──▶ 输出 pptx + 映射表 + 校验表 + 预览 + result.json
```

### ① 内容角色判定

只看**内容形态**，不猜语义（猜错版式比套错版式更容易毁掉一页）：

| 判定条件 | 角色 | 落到版式 |
|---|---|---|
| 第 1 页 | `cover` | Cover |
| 最后一页 | `takeaway` | Takeaway |
| 含表格 | `table` | Table |
| 含图且文字块 ≤1 | `full_figure` | FullFigure |
| 含图且另有文字 | `claim_figure` | ClaimFigure |
| 3 个以上并列文字块 | `two_column` | TwoColumn |
| 其余 | `claim` | Claim |

**源稿常常把标题画成裸文本框**（不在标题占位符里）。只看占位符会得到空标题，
封面搬过去就只剩正文。因此补一条启发式：字号最大且不超过 120 字的文字块
当作标题，并在 `warnings` 里如实记录"标题取自裸文本框"。

### ② 实现方式（诚实说明）

python-pptx **不支持把已有 slide 换到另一个 layout**。硬改 XML 关系
容易产出打不开的文件。所以适配采用"以模板为基座重建、逐页搬运内容"：

1. 用 `deck_spec.py` 生成一份干净的模板 deck
2. 逐页把源稿的文字、图片、表格搬进目标版式的占位符
3. 摘掉模板自带的空白页（`sldIdLst` 移除 **且** `drop_rel`，
   否则包内残留重复 part，保存时报 `Duplicate name: slideN.xml`）
4. 统一格式、填页脚、清空槽

代价是：**源稿里的手动排版细节（特殊对齐、渐变、自定义形状）不会被保留**。
这是有意的取舍 —— 适配的目标是"变成模板的样子"，
不是"保留源稿的每一个装饰"。这个代价写在 `uncertainty` 里。

### ③ 格式统一的四项

| 项 | 做什么 | 为什么 |
|---|---|---|
| 字体 | 显式字体名换成本模板主题字体（标题 major / 正文 minor） | 换模板后最扎眼的就是字体不对 |
| 字号 | 所有字号吸附到最近的阶梯档 `[44,34,26,20,15,11]` | 同一层级在不同页上是 27/28/30pt，一眼看出是拼的 |
| 墨色 | 近黑色（三通道均 ≤100）的正文色统一成模板 ink | "看起来都是黑的"其实每页不一样 |
| 页脚 | 填页脚文字、日期、页码；清掉这一页没用的空占位符 | 空占位符放映时显示 "Click to add text" |

清空占位符有一条踩过的坑：**插过图的占位符仍留在
`slide.placeholders` 里，但它的 `text_frame` 是空的**。先判文字会把它当空槽删掉，
图片随之消失（语义校验当场抓到过）。所以必须先判
`_placeholder_has_content()`（看 XML 里的 `pic`/`tbl`/`graphic`），再判文字。

## 5. 输出

| 文件 | 内容 |
|---|---|
| `adapted_deck.pptx` | 适配后的可编辑 deck |
| `template.pptx` | 本技能生成的模板母版 |
| `layout_map.json` | 逐页映射：源版式 → 目标版式、角色及判定理由、搬移明细 |
| `semantics_check.json` | 逐页语义比对：文字/数字/图片是否不变，差异逐条列出 |
| `audit.json` | 适配后整册审计 + 继承校验 + 模板比对 + 渲染报告 |
| `preview/*.png` | 预览图 |
| `result.json` | 契约要求的结构化结果 |

`result.json` 恒含 `case_id / status / summary / main_result / evidence /
artifacts / rules_applied / uncertainty / changes`。其中 `main_result` 里有两张
**互为分母**的表：

- `source_formatting` —— 适配前源稿有多乱（几种字号、几种字体、几个阶梯外字号）
- `format_unification` —— 适配时实际改了多少处

两张表都要看：只报"改动 0 处"会让人误以为"什么都没做就通过了"，
其实是内容被重写进模板槽位时就没带源稿的格式。把源稿的问题数列出来，
才说明适配确实处理了真问题。

## 6. 边界与已知限制

- **不改内容语义。** 已经用逐页指纹比对强制保证，并且成果可查
  （`semantics_check.json`）。
- **不保留源稿的手工排版。** 见 §4②。特殊对齐、自定义形状、
  动画与切换效果不会迁移 —— 这是"套模板"的固有代价。
- **预览可能是近似的。** 环境无 LibreOffice / office-renderer 时，
  预览由 python-pptx 读回坐标 + Pillow 重绘，用于核对位置/层级/溢出/页序，
  **不能替代真实渲染**；此情形在 `uncertainty` 与 `artifacts.note` 双处声明。
  预览角标始终印着 `APPROX PREVIEW (not real render)`。
- **字体度量依赖本机字体。** 找不到中文字体时退化为 em 估算并声明。
- **角色判定是形态启发式。** 分栏与论点的边界在 3 个文字块附近，
  可能判错；判错只影响套哪个版式，不影响内容。
  每次判定连同理由都写进 `layout_map.json`，可人工复核与改判。
- **不生成内容。** 本技能调整已有稿子的形式；缺内容需要重新做内容。
