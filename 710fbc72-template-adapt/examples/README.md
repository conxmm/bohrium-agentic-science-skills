# 模板适配的用法示例

`_selftest/` 是自动化断言用的夹具；本目录演示**真实调用形态**，
可直接复制成自己的 case.json。

## 示例 1：把组会汇报稿套到统一模板（最常用）

```json
{
  "case_id": "fit-midterm-to-house-style",
  "deck": "input/midterm.pptx",
  "deck_title": "Rate-Aware Scheduling · 中期汇报",
  "output_contract": {
    "deck_file": "可编辑 pptx 路径",
    "slide_count": "页数",
    "layout_map_file": "逐页版式映射表",
    "semantics_check_file": "语义校验表",
    "preview": "预览路径"
  }
}
```

```bash
python3 scripts/template_adapt.py --input case.json --out /app/output
```

会做：逐页判角色 → 映射到模板版式 → 只搬内容 → 统一字体/字号/墨色 →
填页脚页码 → 语义校验 → 出结果。

## 示例 2：只统一格式，不碰版式判断

先跑一次正常适配，若某些页判错角色（见 `layout_map.json` 的 `role_reason`），
用命令行关掉某类统一再重跑，便于定位问题出在哪一步：

```bash
python3 scripts/template_adapt.py --input case.json --out out/ \
        --no-colors
```

可用开关：`--no-fonts`、`--no-ladder`、`--no-colors`。

## 示例 3：只适配指定的一个文件（跳过 case.json 探测）

```bash
python3 scripts/template_adapt.py --input case.json --out out/ \
        --deck input/some_deck.pptx
```

## 示例 4：语义有差异就报错退出（CI 用法）

```bash
python3 scripts/template_adapt.py --input case.json --out out/ --strict
```

`--strict` 下，只要有一页的文字/数字/图片与源稿不一致，就以退出码 4 结束。
适合放进流水线做守门。

## 示例 5：不跑适配，只检查模板能力

模板构建器四个子命令都可单独使用：

```bash
# 生成母版（1 master + 9 版式 + 主题字体）
python3 templates/build_template.py build -o out/template.pptx

# 看任意 deck 的版式/占位符/字号分布
python3 templates/build_template.py inspect out/template.pptx

# 校验某份 deck 是否真的继承了本模板（四项硬条件）
python3 templates/build_template.py verify some_deck.pptx

# 对比两份 deck 的模板结构差异
python3 templates/build_template.py diff a.pptx b.pptx
```

`verify` 通过时退出码 0，失败时 1，适合做守门检查。

## 怎么核对适配结果

按重要性排序，前三条必须看：

1. **`semantics_check.json`** —— 这是最重要的文件。
   `all_content_preserved` 必须为 `true`；逐页看
   `text_unchanged / numbers_unchanged / images_unchanged`。
   如果有页为 false，`numbers_only_before` / `numbers_only_after`
   会直接列出哪个数字变了。
2. **`layout_map.json`** —— 逐页的 `from_layout → to_layout`、判定角色、
   **判定理由**、搬移明细。角色判错在这里一眼能看出来，可人工改判。
3. **`result.json` 的 `uncertainty`** —— 全部读完。
   那是本工具主动交代的"哪里不确定"，包括预览保真度、
   源稿手工排版未保留、字体缺失等。
4. **`audit.json`** —— 适配后整册审计（溢出/字号/长标题/图片比例/
   版式一致性/空占位符）+ 继承校验 + 模板比对。
5. **`main_result.source_formatting` 与 `format_unification`** ——
   前者是"源稿原来有多乱"，后者是"实际改了多少"。
   两个一起看：只报后者会误读成"什么都没做"。
6. **`preview/*.png`** —— 角标写着 `APPROX PREVIEW (not real render)`
   时，只能用来核对位置/层级/溢出/页序，不能当真实排版结论。

## 边界提醒

- 本技能**只改格式与结构，不改内容语义**。文字、数字、单位、图注不动；
  图片只等比缩放。
- **不保留源稿的手工排版**（特殊对齐、自定义形状、动画）。
  这是"套模板"的固有代价，已写进 `uncertainty`。
- **不生成内容**。缺内容是另一个任务。
