"""模板规格的可执行构建器：把"模板"从二进制文件变成可审查的代码。

为什么模板要以代码形式交付：提交包只允许文本文件，`.pptx/.potx` 是二进制，
不可能塞进仓库。但"模板"这件事的核心又不是那个二进制包，而是**它规定的约束**：
版式有哪些、每个版式里占位符在哪、字号阶梯怎么排、字体怎么配、颜色怎么定。
把这些写成 `deck_spec.py`（唯一真源），再由本脚本现场生成 `.pptx` 母版，
得到的是比二进制模板更可审查的产物 —— 差异可以 diff，约束可以断言。

本脚本做四件事：
  1. `build`    —— 从 spec 生成一份带真实母版 / 9 个版式 / 主题字体的 pptx
  2. `inspect`  —— 读任意 pptx，输出它的版式清单、占位符几何、字号分布
  3. `verify`   —— 校验一份 pptx 是否"真的"继承了这个模板（而非只是长得像）
  4. `diff`     —— 对比两份 pptx 的版式与字体结构，输出可读差异

用法：
    python templates/build_template.py build  -o out/template.pptx
    python templates/build_template.py inspect out/template.pptx
    python templates/build_template.py verify  some_deck.pptx
    python templates/build_template.py diff    a.pptx b.pptx
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "scripts"))

EMU_PER_PT = 12700


def cmd_build(args) -> int:
    """生成母版 pptx（真实 slideMaster + 9 个 slideLayout + 主题字体）。"""
    import deck_spec
    from pptx import Presentation

    from slidekit import master

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    prs = master.build_master_deck(deck_spec)
    prs.save(str(out))

    # 读回验证：必须能在新进程里重新打开，否则"生成成功"是假的
    back = Presentation(str(out))
    meta = getattr(prs, "_slidekit_meta", {})
    report = {
        "output": str(out),
        "bytes": out.stat().st_size,
        "slide_size_pt": [round(back.slide_width / EMU_PER_PT, 1),
                          round(back.slide_height / EMU_PER_PT, 1)],
        "masters": len(back.slide_masters),
        "layouts": [l.name for l in back.slide_masters[0].slide_layouts],
        "theme_fonts": master.read_theme_fonts(str(out)),
        "build_meta": meta,
        "readback_ok": True,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def cmd_inspect(args) -> int:
    """读一份 pptx，报告它的版式/占位符/字号结构。"""
    from pptx import Presentation
    from pptx.util import Pt  # noqa: F401

    from slidekit import master, metrics

    prs = Presentation(args.pptx)
    info = master.index_template(prs)

    # 实际用到的字号分布（判断是否遵守阶梯）
    sizes: dict[float, int] = {}
    for slide in prs.slides:
        for sh in slide.shapes:
            if not getattr(sh, "has_text_frame", False):
                continue
            for p in sh.text_frame.paragraphs:
                for r in p.runs:
                    if r.font.size is not None:
                        sz = round(r.font.size.pt, 1)
                        sizes[sz] = sizes.get(sz, 0) + 1
    print(json.dumps({
        "file": args.pptx,
        "slide_count": len(prs.slides),
        "theme_fonts": master.read_theme_fonts(args.pptx),
        "layouts": [{"index": l["index"], "name": l["name"],
                     "placeholders": [{"idx": p["idx"], "type": p["type"],
                                       "box": p["box"]} for p in l["placeholders"]]}
                    for l in info["layouts"]],
        "font_sizes_in_use": dict(sorted(sizes.items(), reverse=True)),
        "font_sizes_outside_ladder": metrics.sizes_off_ladder(
            list(sizes), [11, 15, 20, 26, 34, 44]),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_verify(args) -> int:
    """校验一份 deck 是否真的继承本模板。

    四项必须同时成立才算通过：
      1. 每张 slide 都挂在某个 layout 上（不是裸形状堆积）
      2. 主题字体（latin / ea）与本模板一致
      3. 版式名集合与本模板一致
      4. 页面尺寸一致
    只对得上"长得像"不够 —— 换了主题的 deck 打印出来一样，改起来完全不同。
    """
    import deck_spec
    from slidekit import master

    inh = master.verify_inheritance(args.pptx)
    cmp_ = master.compare_to_spec(args.pptx, deck_spec)
    # 版式顺序可能与 spec 声明顺序不同（python-pptx 保留母版原始顺序），
    # 因此这里比集合而不是比列表序。
    names_ok = (not cmp_["layouts_missing"]) and (not cmp_["layouts_extra"])
    ok = (inh.get("all_inherited") is True
          and cmp_.get("theme_fonts_match") is True
          and names_ok
          and cmp_.get("slide_size_match") is True)
    rep = {
        "file": args.pptx,
        "verdict": "PASS" if ok else "FAIL",
        "checks": {
            "slide_all_inherited": inh.get("all_inherited"),
            "theme_fonts_match": cmp_.get("theme_fonts_match"),
            "layout_names_match": names_ok,
            "slide_size_match": cmp_.get("slide_size_match"),
        },
        "theme_fonts": cmp_["theme_fonts"],
        "expected_fonts": {"latin": cmp_["expected_latin"],
                           "ea": cmp_["expected_ea"]},
        "layouts_present": cmp_["layout_names"],
        "layouts_missing": cmp_["layouts_missing"],
        "layouts_extra": cmp_["layouts_extra"],
        "slide_size_pt": cmp_["slide_size_pt"],
        "slides": inh.get("slides", []),
    }
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def cmd_diff(args) -> int:
    """对比两份 pptx 的版式与字体结构，输出可读差异。"""
    from slidekit import master

    a = master.index_template(args.a)
    b = master.index_template(args.b)
    na = [l["name"] for l in a["layouts"]]
    nb = [l["name"] for l in b["layouts"]]
    fa = master.read_theme_fonts(args.a)
    fb = master.read_theme_fonts(args.b)
    rep = {
        "a": args.a, "b": args.b,
        "layouts_only_in_a": [n for n in na if n not in nb],
        "layouts_only_in_b": [n for n in nb if n not in na],
        "layout_order_same": na == nb,
        "theme_fonts": {"a": fa, "b": fb,
                        "same": fa == fb},
        "slide_size": {"a": a["slide_size_pt"], "b": b["slide_size_pt"],
                       "same": a["slide_size_pt"] == b["slide_size_pt"]},
    }
    rep["identical_structure"] = (
        not rep["layouts_only_in_a"] and not rep["layouts_only_in_b"]
        and rep["layout_order_same"] and rep["theme_fonts"]["same"]
        and rep["slide_size"]["same"])
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="模板规格构建器 / 检查器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="从 deck_spec.py 生成母版 pptx")
    b.add_argument("-o", "--output", default="template.pptx")
    b.set_defaults(func=cmd_build)

    i = sub.add_parser("inspect", help="查看任意 pptx 的结构")
    i.add_argument("pptx")
    i.set_defaults(func=cmd_inspect)

    v = sub.add_parser("verify", help="校验 deck 是否继承本模板")
    v.add_argument("pptx")
    v.set_defaults(func=cmd_verify)

    d = sub.add_parser("diff", help="对比两份 pptx 的模板结构")
    d.add_argument("a")
    d.add_argument("b")
    d.set_defaults(func=cmd_diff)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
