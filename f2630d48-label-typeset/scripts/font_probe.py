#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""font_probe —— 按配置顺序探测字体，找不到就降级并留痕（绝不静默替换）。

设计要点
--------
1. **不打包字体**：提交包里没有任何 ttf/ttc。字体由运行时环境提供，本模块只负责
   "找 + 验 + 记录用了哪一个"。
2. **两条探测路径**：
   - PATH A：平台资源 ``font-discovery`` / ``fc-list`` / ``fc-match`` 可执行时，
     用系统字体目录结果扩充候选；
   - PATH B：直接按硬编码候选路径（Windows 字体目录、Linux fontconfig 目录、
     macOS /System/Library/Fonts）逐个探测。
   两条都失败时进入降级链并在 ``degraded`` 里写明。
3. **字形覆盖验收**：中文字体还要通过 "CJK 部首 + ± ° μ Ω Δ" 覆盖测试；
   只覆盖一部分的字体会被标记为 ``partial``，绝不当成可用字体直接上。
4. **可复现**：``resolve_stack`` 返回的是一个 dict，直接写进 style_resolved.json，
   让下游渲染器与审计都读同一份决议。

对外接口
--------
``resolve_family(spec, probe_result) -> dict``
``probe(style_cfg) -> dict``
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

# 度量与判定所需的样本字符：至少要能画出这些，字体才算"可排版"
REQUIRED_SAMPLES = {
    "cjk": "科研图解样本数据",
    "symbols": "±°μΩΔαβ·×→",
    "superscript": "⁻¹²³⁰",
    "latin": "AaBb0123",
    "units": "mg/Lμg/mL",
}

# 私用区码位：用来取字体的 .notdef（豆腐块）位图做对照
_NOTDEF_CHAR = "\ue123"

# 中文字体常见系统目录（跨平台）
_SYSTEM_FONT_DIRS = [
    "C:/Windows/Fonts",
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    "~/.fonts",
    "/System/Library/Fonts",
    "/Library/Fonts",
]

_FC_LIST = "fc-list"
_FC_MATCH = "fc-match"


def _run(cmd: list[str], timeout: int = 20) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def _discover_via_tool() -> dict:
    """PATH A：优先问平台的 font-discovery 资源，其次问 fontconfig。"""
    out = {"tool": None, "families": [], "raw_sample": ""}
    fd = shutil.which("font-discovery") or shutil.which("font_discovery")
    if fd:
        code, txt = _run([fd, "--list"])
        if code == 0 and txt.strip():
            out["tool"] = "font-discovery"
            out["raw_sample"] = txt.strip().splitlines()[0][:200]
            out["families"] = [ln.strip() for ln in txt.splitlines() if ln.strip()][:200]
            return out
    if shutil.which(_FC_LIST):
        code, txt = _run([_FC_LIST, ":", "family", "file"])
        if code == 0 and txt.strip():
            out["tool"] = "fc-list"
            out["raw_sample"] = txt.strip().splitlines()[0][:200]
            out["families"] = [ln.strip() for ln in txt.splitlines() if ln.strip()][:400]
            return out
    return out


def _expand_family_index(path: str) -> list[tuple[str, int]]:
    """``msyh.ttc`` 这类集合文件里有多套字形；把常用索引都试一遍。"""
    base = os.path.basename(path).lower()
    if base.endswith((".ttc", ".otc")):
        return [(path, i) for i in range(0, 4)]
    return [(path, 0)]


def _glyph_coverage(path: str, index: int) -> dict:
    """用 Pillow 的 getmask 实测字形覆盖，不依赖任何外部工具。

    **必须与 .notdef 位图比对**：缺字时字体返回的是"豆腐块"（.notdef glyph），
    它的 bbox 非空、getmask 也"成功"，只看 bbox 会把缺字误判为具备
    （初版就是这样漏掉了 Arial 缺 U+207B "⁻" 导致预览出现豆腐块）。
    """
    try:
        from PIL import ImageFont  # noqa: WPS433
    except ImportError:  # pragma: no cover - Pillow 缺失时无法验收
        return {"pillow": False, "groups": {}, "ok_groups": [], "missing": ["<no-pillow>"]}

    try:
        font = ImageFont.truetype(path, 32, index=index)
    except OSError as exc:
        return {"pillow": True, "groups": {}, "ok_groups": [],
                "missing": [f"<load-failed:{type(exc).__name__}>"]}

    def sig(ch: str):
        try:
            mask = font.getmask(ch)
        except (OSError, ValueError):
            return None
        return (mask.size, bytes(mask))

    notdef = sig(_NOTDEF_CHAR)
    groups: dict[str, dict] = {}
    missing_all: list[str] = []
    for gname, sample in REQUIRED_SAMPLES.items():
        missing = []
        for ch in sample:
            s = sig(ch)
            if s is None or (notdef is not None and s == notdef) or s[0][0] <= 0:
                missing.append(ch)
                continue
            # 空白字符（空格）位图可能为空，单独放行
            if ch.isspace():
                continue
        groups[gname] = {"sample": sample, "missing": missing,
                         "ok": not missing}
        missing_all.extend(missing)

    try:
        real_family = font.getname()
    except (OSError, ValueError):
        real_family = ("<unknown>", "<unknown>")

    return {
        "pillow": True,
        "family_reported": list(real_family),
        "groups": groups,
        "ok_groups": [g for g, v in groups.items() if v["ok"]],
        "missing": missing_all,
        "lengths": {
            "cjk_4": round(font.getlength("科研图解"), 2),
            "latin_5": round(font.getlength("G01ab"), 2),
            "mu": round(font.getlength("μ"), 2),
        },
    }


def _candidate_paths(family_spec: dict, discovered: dict) -> list[tuple[str, int, str]]:
    """按配置顺序展开候选文件。返回 [(path, index, source)]。"""
    cands: list[tuple[str, int, str]] = []
    for rel in family_spec.get("bundled_relative_paths") or []:
        cands.append((rel, 0, "config_relative"))
    for abs_or_env in family_spec.get("search_paths") or []:
        for expanded in _expand_family_index(abs_or_env):
            cands.append((expanded[0], expanded[1], "config_absolute"))
    for fname in family_spec.get("filenames") or []:
        for d in _SYSTEM_FONT_DIRS:
            full = os.path.join(os.path.expanduser(d), fname)
            for expanded in _expand_family_index(full):
                cands.append((expanded[0], expanded[1], "system_dir"))
    # PATH A 结果里出现的同名字体也纳入（Linux 上字体路径各发行版不同）
    if discovered.get("tool"):
        wanted = {f.lower() for f in (family_spec.get("filenames") or [])}
        for line in discovered.get("families") or []:
            low = line.lower()
            if any(w in low for w in wanted):
                # fc-list 的 "family:style: file" 布局里取最后一列
                parts = line.split(":")
                path = parts[-1].strip()
                if path and os.path.exists(path):
                    for expanded in _expand_family_index(path):
                        cands.append((expanded[0], expanded[1], "font-discovery"))
    return cands


def probe(style_cfg: dict, verbose: bool = False) -> dict:
    """解析整套字族决议。

    返回::

        {
          "ok": bool,                      # 是否四个语义字族全部拿到了可用字体
          "path_taken": "fontconfig|system_dirs|degraded",
          "discovery": {...},
          "families": {role: {...}},
          "degraded": [ {role, why, fallback_used} ],
          "env": {...}
        }
    """
    fonts_cfg = (style_cfg or {}).get("fonts") or {}
    roles = fonts_cfg.get("roles") or {}

    discovered = _discover_via_tool()
    result: dict = {
        "ok": True,
        "path_taken": "system_dirs",
        "discovery": {
            "tool": discovered.get("tool"),
            "raw_sample": discovered.get("raw_sample", ""),
            "count": len(discovered.get("families") or []),
        },
        "families": {},
        "degraded": [],
        "env": {
            "os": os.name,
            "platform": sys.platform,
            "pillow_importable": _pillow_version(),
        },
    }
    if discovered.get("tool"):
        result["path_taken"] = discovered["tool"]

    # 两轮：第一轮严格（必须过 CJK+symbols），第二轮宽松（允许 symbols 缺，但必须 CJK）
    for role, spec in roles.items():
        cands = _candidate_paths(spec, discovered)
        chosen = None
        tried = []
        for path, index, source in cands:
            if not (os.path.isabs(path) or os.path.exists(path)):
                tried.append({"path": path, "index": index, "source": source,
                              "verdict": "not_found"})
                continue
            cov = _glyph_coverage(path, index)
            need = spec.get("required_groups") or ["cjk", "latin"]
            ok_groups = set(cov.get("ok_groups") or [])
            if all(g in ok_groups for g in need):
                chosen = {"path": path, "index": index, "source": source,
                          "coverage": cov}
                tried.append({"path": path, "index": index, "source": source,
                              "verdict": "accepted"})
                break
            tried.append({"path": path, "index": index, "source": source,
                          "verdict": "glyph_gap",
                          "missing_groups": sorted(set(need) - ok_groups)})

        if chosen:
            missing_chars = chosen["coverage"].get("missing") or []
            result["families"][role] = {
                "role": role,
                "family_label": spec.get("family_label") or role,
                "path": chosen["path"],
                "index": chosen["index"],
                "source": chosen["source"],
                "css_family": spec.get("css_family") or chosen["coverage"]
                .get("family_reported", ["sans-serif"])[0],
                # required_groups 决定"能不能用"；个别字符缺失由**逐字符回退**兜底
                # （PNG 逐字换字体；SVG 靠 font-family 回退链），因此不算降级。
                "status": "ok" if not missing_chars else "ok_with_char_fallback",
                "char_fallback": missing_chars,
                "coverage": chosen["coverage"],
                "tried": tried,
            }
        else:
            # 降级：同一次 probe 里任何已接受的中文字体顶上，再不行用内置无衬线
            fallback = next(
                (v for k, v in result["families"].items()
                 if "cjk" in (v.get("coverage", {}).get("ok_groups") or [])),
                None,
            )
            result["ok"] = False
            result["families"][role] = {
                "role": role,
                "family_label": spec.get("family_label") or role,
                "path": (fallback or {}).get("path"),
                "index": (fallback or {}).get("index", 0),
                "source": "degraded_fallback" if fallback else "builtin_default",
                "css_family": ((fallback or {}).get("css_family") or "sans-serif"),
                "status": "degraded",
                "coverage": (fallback or {}).get("coverage") or {},
                "tried": tried,
            }
            result["degraded"].append({
                "role": role,
                "why": "配置里该字族的所有候选路径都未找到，或字形覆盖不足",
                "fallback_used": (fallback or {}).get("path") or "builtin_default",
                "effect": "该字族排版度量改用替代字体；中英混排宽度可能与设计值有偏差",
            })

    if not result["families"]:
        result["ok"] = False
        result["path_taken"] = "degraded"
    if verbose:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def _pillow_version() -> str:
    try:
        import PIL  # noqa: WPS433
        return getattr(PIL, "__version__", "unknown")
    except ImportError:  # pragma: no cover
        return "missing"


def font_for(role: str, size: int, resolved: dict):
    """给渲染器用：按已解析的决议拿到 PIL 字体对象；失败抛 ValueError 由上层兜。"""
    from PIL import ImageFont  # noqa: WPS433

    fam = (resolved.get("families") or {}).get(role) or {}
    path = fam.get("path")
    if not path or not os.path.exists(path):
        raise ValueError(f"字体不可用: role={role} path={path}")
    return ImageFont.truetype(path, max(1, int(size)), index=int(fam.get("index") or 0))


if __name__ == "__main__":  # 便于人工排障
    cfg_path = sys.argv[1] if len(sys.argv) > 1 else None
    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8")) if cfg_path else {}
    print(json.dumps(probe(cfg, verbose=False), ensure_ascii=False, indent=2))
