# SUBMISSION：学术演示稿的生成与编辑

## 好任务

这道题要求在一个**已经有稿子**的前提下做修订，而不是从零生成。这个前提
决定了任务真正难在哪，也决定了什么样算做好了：

- **改完还得是对的。** 起始稿是一份真实的、带毛病的中期汇报稿：一张页塞了
  9 条超长 bullet 且字号写死 18pt（必然出框）；标题写成 `38.1%` 而论文是
  `38%`（印象式四舍五入，评审一核对就会发现）；图注写的是 "FIFO 与本方法
  对比"，图上却只有一条自我标定的曲线（图与注不符）；一半页面没有讲解备注，
  另一半把正文原样抄进备注（上台等于没有提词）；标题是裸文本框、不在占位符里
  （换主题、改字号全都不跟随）。任务要求把这些都修掉，**且不许把术语、
  符号和数字改样**。
- **要能回到任意一版。** "改坏了手动改回去"在真实工作里是行不通的，
  任务明确要求版本迭代能力，所以必须留下每一版的快照与逐页 diff。
- **受众/时长是硬约束。** 同一份内容给导师、给同行、给评审，条数与密度
  不该一样；这不是风格问题，是页数预算问题。

所以这不是"会不会改字"的题，而是**"改了以后能不能证明没改坏"**的题。
判断好坏的客观锚点是：改动后整册审计违规数是否下降、术语与数字是否还在、
被删内容是否有记录、能不能精确回退。

## 好作品

### 做了什么

一个可编辑 pptx 的修订工具，入口 `scripts/ppt_edit.py --input --out`，
外加 `scripts/slidekit/` 下 14 个可单独测试的模块。

核心不是一堆文本替换函数，而是三件互相咬合的事：

**1. 术语与数字是硬约束，不是"尽量保留"。**
`protected_terms()` 抽出缩写（`GPU`/`FIFO`/`p99`）、驼峰标识、带单位数值
（`4121 ms`/`61.4 jobs/min`/`38%`）与连字符术语。压缩时按从句打分：
含术语 +100、含数字 +50、首句 +30；**权重 ≥100 的从句即使超预算也保留**。
真被挤出预算时把该从句补回来，并在 `protected_lost` 里如实记录、把
`status` 降为 `partial`。这是"术语一致"从口号变成可执行检查的地方。

**2. 版本链 + 可验证的回退。**
每轮编辑落 `v{n}.pptx` + `v{n}.json`（页面纯文本快照），
`version_log.json` 记 op / 为什么改 / 逐页 diff / 术语校验。
回退是把 `v{n}.pptx` 复制回交付路径并追加一条 rollback 轮次 ——
不是重新生成一遍"看起来像"的东西。

**3. 先搬家，再改字。**
起始稿的标题是裸文本框，不在任何占位符里。在这种稿子上调字号、换主题、
批量统一，全都不会跟随。所以 `fix` 的顺序是
**theme（迁到真实母版版式）→ 内容修正 → 备注**；在错误的结构上改字，
等于把正确的事做在错误的地方。

### 关键设计取舍

| 取舍 | 选择 | 理由 |
|---|---|---|
| 压缩算法 | 从句加权贪心装入，而非按字数截断 | 截断会切掉 `CPU`→`CP`，也会把数字砍半 |
| 术语被挤出预算 | 保留术语、如实记录、降级状态 | 宁可少压一点，也不能让术语消失而不报告 |
| 扩写 | 只追加论文原句；无原句则 `added=0` | "扩写"最容易被做成编造 |
| 旧页处理 | 摘 `sldIdLst` **且** `drop_rel` | 只摘 sldId 会让 package 残留旧 part，保存时出 `Duplicate name: slideN.xml`，文件在别的软件里打不开 |
| 备注 | 只写"怎么讲"，不引用正文 | 备注复述页面文字等于没有提词，用 `overlap_ratio` 复核 |
| 插图 | 原图不可得时插"证据卡"（图注+定位+明确未重绘） | 重绘一条"看起来像数据"的曲线是最坏的作弊 |

### 交付物

```
SKILL.md                    技能说明（8 节骨架）
SUBMISSION.md               本文件
GITHUB_URL.txt              仓库地址
scripts/ppt_edit.py         入口（--input/--out）
scripts/slidekit/           14 个模块：editops / startdeck / audit / master /
                            metrics / render / deckbuild / footers / figures /
                            notes / narrative / paperparse / assemble / caseio
templates/deck_spec.py      母版规格（行为唯一真源）
_selftest/                  自测夹具与 44 项断言（不提交）
```

## 好效果

以下是**在本机真实执行**的结果，不是设计意图。

### 自测通过情况

`python _selftest/run_selftest.py` → **44/44 通过**。断言覆盖：

- **T1 全流程**：`status=ok`；契约字段全非空；pptx 被 `python-pptx` 读回
  6 页且每页 `slide_layout.name != "Blank"`（确认已挂在真实版式上）；
  版本链 7 版；预览 PNG 生成；`diff_report.md` 存在。
- **T2 回退**：`rollback --to 2` 后用 `editops.snapshot()` 比对，
  回退后的文件与 `v2.pptx` 快照**逐页文本完全相等**。
- **T3 术语保护**：3 组样本 × 3 档压缩率（0.3/0.5/0.75），
  `protected_lost` **全为空**；`4121 ms`/`2555 ms`/`p99` 全部保留在结果里；
  压缩率落在 0.36–0.86（不会原文照抄）。
- **T4 拒绝编造**：无原句时 `added=0` 且正文不变；有原句时逐字追加。
- **T6/T7 失败路径**：缺 `case.json` → `status=failed` 且不裸崩；
  起始稿不存在 → `status=failed` 且 summary 里点名缺哪个文件。
- **T8 字体缺失**：强制无中文字体仍产出 pptx，并在 `uncertainty` 声明。
- **T9**：同一份文件 diff 为 0 页（不会假装改过）。

### 在实际起始稿上的效果

对内置起始稿（6 类故意保留的问题）跑 `fix`：

```
审计违规 18 → 0
版本链   baseline → theme → compress → retarget → set_title → notes_fix
status   ok
```

逐项对应：

| 起始稿问题 | 修复动作 | 实测结果 |
|---|---|---|
| 裸文本框（E1） | `theme` 迁到 Cover/Claim/Takeaway 版式 | `font_ladder` 违规 8 → 0 |
| 9 条超长 bullet + 写死 18pt（E5） | `compress ratio=0.34` | `text_overflow` 1 → 0 |
| `38.1%` vs 论文 `38%`（E2） | `set_title` 改正 | 标题与原文一致 |
| 图注/图不符（E3）、自造假图（E4） | `figures` 复核 | 图内 `FAKE` 标注被识别，未作为证据引用 |
| 备注缺失/复述（E6） | `notes_fix` | `all_have_notes=True`、`all_not_repeating=True` |

### 踩到并修掉的真实 bug（都是跑出来才发现的）

这些不是"设计时就想到了"，是执行后暴露、定位、修掉、再验证的：

1. `fit_font_size` 用 `range(start_index, len(ladder)-1, -1)` 永远到不了
   最后一档，导致"明明框高 293pt、内容只要 13.4pt，却报 fits=False"。
2. `result.update({"detail": {...}})` 会把整个 `detail` 字典**替换**掉，
   锚点与 bullet 数在 update 后消失。改为 `result["detail"].update(...)`。
3. 摘 `sldId` 但没 `drop_rel`，保存时报
   `UserWarning: Duplicate name: 'ppt/slides/slide6.xml'` ——
   旧页 part 仍被序列化，文件在别的软件里会打不开。
4. 压缩把 `CPU` 切成 `CP`、把术语所在从句整段删掉。改为从句加权 +
   术语回补，实测 `protected_lost` 归零。
5. 备注生成时引用了正文片段，`overlap_ratio` 0.533 超阈值；
   改为只写"讲法"，实测降到阈值内。
6. 二次运行 rollback 时版本链是空的（每次重新初始化）——
   加 `VersionChain.open_existing()`，让回退能读到上一轮历史。

### 没做到 / 需要注意

- **预览不是真实渲染。** 本机无 LibreOffice / office-renderer，
  预览由 python-pptx 读回坐标 + Pillow 重绘，已在 `uncertainty`
  与 `artifacts.note` 双处声明。真实排版需在装有 Office 的机器上复核。
- **字体度量是估算。** 本机有 `msyh.ttc` 等中文字体，度量走 FreeType；
  换到无字体环境会退化为 em 估算（已在 T8 验证降级路径真的能跑）。
- **不生成论文内容。** 本技能编辑已有稿子；事实来源仍需外部提供。
