# 提交前自查（G01）

## 1. 机器自查（仓库内）

```powershell
$PY='<python>'
& $PY 'repo\docs\check_submission.py' 'repo\c6011c12-series-style'
```
要求输出 `PASS`：文件类型白名单、文件数 ≤50、单文件 ≤500KB、合计 ≤2MB、无凭据、
`SKILL.md` frontmatter 合法、`SUBMISSION.md` 含三块、`GITHUB_URL.txt` 首行为 GitHub 链接。

## 2. 手动逐项确认

- [ ] 提交包里**没有任何**二进制：`png jpg jpeg gif pdf docx pptx xlsx zip ttf otf woff` 等
- [ ] `_selftest/` **不提交**（含 PNG 产物，属于本地验证记录）
- [ ] 所有生成的图（SVG/PNG）路径都指向 `/app/output`，脚本里没有写进包内的路径
- [ ] 包内任何文件都不含账号/密码/token/API Key（`check_submission.py` 会扫常见模式）
- [ ] `SKILL.md` 八节骨架齐全，`description` 是第三人称触发条件
- [ ] `SUBMISSION.md` 三块（好任务/好作品/好效果）都在，且"好效果"只写真实跑过的验证

## 3. 功能自查（本地）

```powershell
& $PY 'repo\c6011c12-series-style\scripts\unify_series.py' `
      --input 'repo\c6011c12-series-style\examples\example_case.json' `
      --out   'repo\c6011c12-series-style\_selftest\output'
```
期望：退出码 0，`result.json.status == "ok"`，`figures/` 下有 3 组 svg+png。

```powershell
& $PY 'repo\c6011c12-series-style\_selftest\run_selftest.py'
```
期望：`PROBLEMS: none`（覆盖 happy / incremental / missing / empty / badjson /
badstyle / nofont / badsvg 八类场景）。

## 4. 结果诚实性自查

- [ ] `result.json.status` 与真实情况一致（有降级就是 `partial`，不能写 `ok`）
- [ ] `evidence[]` 里每条 claim 都能在 `audit_report.json` 里找到对应数字
- [ ] `uncertainty[]` 覆盖了所有降级：字体、图标、字段适配、PNG 路径
- [ ] `artifacts[]` 里列出的每个路径都真实存在（没有"预告"式条目）

## 5. 文件清单（本包）

```
SKILL.md  SUBMISSION.md  GITHUB_URL.txt
scripts/  unify_series.py figure_render.py svg_draw.py svg_to_png.py
          png_preview.py series_audit.py font_probe.py run_guard.py
templates/ style_config.json assets_mapping.json icons/library.json
examples/ example_case.json README.md
docs/     METHOD.md LIMITS.md SELFCHECK.md
```
