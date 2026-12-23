#!/usr/bin/env python3
"""把 skill 目录打成平台上可直接提交的干净暂存区（并可选提交）。

为什么需要这一步：开发过程会在 skill 目录里留下 `_selftest/` 与 `__pycache__/`，
里面可能有 pptx / png / pyc 等二进制。直接 zip 整个目录会让提交包不合法（整份 0 分）。
本脚本只保留白名单文本文件。

用法:
    # 只打包到暂存区并自查
    python docs/package_skill.py --dir a0e888fa-cleansing
    python docs/package_skill.py --all

    # 打包 + 自查 + 提交（需 PLAYGROUND_TOKEN）
    python docs/package_skill.py --dir a0e888fa-cleansing --submit \
        --challenge-id challenge-a0e888fa --trace _traces/xxx.jsonl

暂存区根路径 = `<staging>/<skill-dir-name>/`，即 SKILL.md 位于包根。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

TEXT_EXT = {
    ".md", ".txt", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".csv", ".tsv",
    ".tex", ".py", ".sh", ".js", ".mjs", ".ts", ".html", ".css", ".svg", ".xml",
    ".ini", ".cfg", ".rst", ".bib", ".m", ".r",
}
SKIP_DIRS = {"_selftest", "__pycache__", ".git", "node_modules", ".venv", "venv", ".pytest_cache"}

REPO = Path(__file__).resolve().parent.parent
STAGING = REPO.parent / "_staging"
PY = sys.executable


def collect_text_files(root: Path) -> tuple[list[Path], list[Path]]:
    """返回 (保留的文本文件, 被排除的文件)。"""
    keep: list[Path] = []
    dropped: list[Path] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            dropped.append(p)
            continue
        ext = p.suffix.lower()
        if ext in TEXT_EXT or p.name in ("LICENSE", "GITHUB_URL.txt"):
            keep.append(p)
        else:
            dropped.append(p)
    return keep, dropped


def stage(skill_dir: Path) -> Path:
    keep, dropped = collect_text_files(skill_dir)
    out = STAGING / skill_dir.name
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for f in keep:
        dest = out / f.relative_to(skill_dir)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dest)

    print(f"== {skill_dir.name} ==")
    print(f"   保留 {len(keep)} 个文本文件, 排除 {len(dropped)} 个")
    if dropped:
        shown = ", ".join(str(d.relative_to(skill_dir)) for d in dropped[:8])
        more = "" if len(dropped) <= 8 else f" ...(+{len(dropped) - 8})"
        print(f"   已排除: {shown}{more}")
    total = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"   包体积: {total / 1024:.1f} KB")
    return out


def run_check(path: Path) -> bool:
    proc = subprocess.run(
        [PY, str(REPO / "docs" / "check_submission.py"), str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    sys.stdout.write(proc.stdout)
    if proc.stderr.strip():
        sys.stderr.write(proc.stderr)
    return proc.returncode == 0


def find_node() -> str:
    cand = Path.home() / ".dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node.exe"
    if cand.is_file():
        return str(cand)
    found = shutil.which("node")
    if found:
        return found
    sys.exit("找不到 node.exe")


CLI = Path(r"C:\Users\Lenovo\Desktop\bohrium_work\cli\package\dist\index.js")


def submit(staged: Path, challenge_id: str, trace: Path) -> int:
    node = find_node()
    env = dict(os.environ)
    env.setdefault("PLAYGROUND_TOKEN", os.environ.get("PLAYGROUND_TOKEN", ""))
    if not env["PLAYGROUND_TOKEN"]:
        sys.exit("PLAYGROUND_TOKEN 未设置")
    cmd = [node, str(CLI), "submit",
           "--challenge-id", challenge_id,
           "--outputs", str(staged),
           "--trace", str(trace),
           "--model", "deepseek-v4.1-flash",
           "--harness", "deepseek-harness"]
    print(f"\n$ {' '.join(cmd[:4])} ... --outputs {staged.name} --trace {trace.name}")
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)
    sys.stdout.write(proc.stdout)
    if proc.stderr.strip():
        sys.stderr.write(proc.stderr)
    return proc.returncode


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=None, help="skill 目录名")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--submit", action="store_true")
    ap.add_argument("--challenge-id", default=None)
    ap.add_argument("--trace", type=Path, default=None)
    ap.add_argument("--dry-run", action="store_true", help="提交前先 dry-run")
    args = ap.parse_args()

    if args.all or not args.dir:
        targets = [p for p in sorted(REPO.iterdir())
                   if p.is_dir() and (p / "SKILL.md").is_file()]
    else:
        targets = [REPO / args.dir]
        if not targets[0].is_dir():
            sys.exit(f"目录不存在: {targets[0]}")

    if not targets:
        sys.exit("没有找到任何含 SKILL.md 的目录")

    STAGING.mkdir(exist_ok=True)
    ok = 0
    staged_paths: list[Path] = []
    for t in targets:
        staged = stage(t)
        staged_paths.append(staged)
        if run_check(staged):
            ok += 1
        print()

    print(f"{'=' * 60}\n{ok}/{len(targets)} 打包并通过自查\n暂存区: {STAGING}")

    if args.submit:
        if not (args.challenge_id and args.trace):
            sys.exit("--submit 需要 --challenge-id 与 --trace")
        if args.dir is None:
            sys.exit("--submit 只能对单个 --dir 使用")
        return submit(staged_paths[0], args.challenge_id, args.trace)

    return 0 if ok == len(targets) else 1


if __name__ == "__main__":
    raise SystemExit(main())
