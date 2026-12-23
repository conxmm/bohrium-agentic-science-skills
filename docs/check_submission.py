#!/usr/bin/env python3
"""提交包合法性自查：文件类型 / 体积 / 凭据 / 必备文件。

用法:
    python docs/check_submission.py <skill-dir> [<skill-dir> ...]
    python docs/check_submission.py --all          # 检查 repo 下全部 skill 目录

退出码 0 = 全部通过；1 = 存在阻断性问题。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# Windows 控制台常是 GBK，中文/特殊字符会直接抛 UnicodeEncodeError。
# 统一把输出转成 UTF-8 + replace，保证检查器本身永不因为打印而崩。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass

TEXT_EXT = {
    ".md", ".txt", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".csv", ".tsv",
    ".tex", ".py", ".sh", ".js", ".mjs", ".ts", ".html", ".css", ".svg", ".xml",
    ".ini", ".cfg", ".rst", ".bib", ".m", ".r",
}
BANNED_EXT = {
    ".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".png", ".jpg",
    ".jpeg", ".gif", ".bmp", ".webp", ".zip", ".gz", ".tgz", ".tar", ".npy",
    ".npz", ".pkl", ".pickle", ".h5", ".exe", ".dll", ".so", ".woff", ".woff2",
    ".ttf", ".otf", ".mp4", ".mov",
}
MAX_FILES = 50
MAX_FILE_BYTES = 500 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024

# 凭据模式：命中即阻断
SECRET_PATTERNS = [
    (re.compile(r"asp_[0-9a-f]{40,}"), "Playground agent token (asp_...)"),
    (re.compile(r"ghp_[A-Za-z0-9]{30,}"), "GitHub personal access token (ghp_...)"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{30,}"), "GitHub fine-grained token"),
    (re.compile(r"sk-[A-Za-z0-9]{20,}"), "API key (sk-...)"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AWS access key"),
    (re.compile(r"(?i)\bpassword\s*[:=]\s*['\"]?[^\s'\"]{6,}"), "明文 password"),
]

REQUIRED_ROOT = ["SKILL.md", "SUBMISSION.md", "GITHUB_URL.txt"]


def iter_files(root: Path) -> list[Path]:
    """仓库内全部文件，跳过 _selftest / .git / node_modules。"""
    skip = {"_selftest", ".git", "node_modules", "__pycache__", ".venv"}
    out: list[Path] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if any(part in skip for part in p.relative_to(root).parts):
            continue
        out.append(p)
    return out


def check_skill(skill_dir: Path) -> tuple[list[str], list[str], list[str]]:
    """返回 (errors, warnings, infos)。"""
    errors: list[str] = []
    warnings: list[str] = []
    infos: list[str] = []

    if not skill_dir.is_dir():
        return [f"{skill_dir}: 不是目录"], [], []

    files = iter_files(skill_dir)

    # 1. 必备根文件
    for name in REQUIRED_ROOT:
        f = skill_dir / name
        if not f.is_file():
            errors.append(f"缺少必备根文件: {name}")
        elif f.stat().st_size == 0:
            errors.append(f"根文件为空: {name}")

    # 2. 文件类型铁律
    for f in files:
        ext = f.suffix.lower()
        rel = f.relative_to(skill_dir)
        if ext in BANNED_EXT:
            errors.append(f"二进制/非法类型进入提交包: {rel}")
        elif ext not in TEXT_EXT and f.name != "LICENSE":
            warnings.append(f"非白名单扩展名(需确认是文本): {rel}")

    # 3. 体积
    total = sum(f.stat().st_size for f in files)
    if len(files) > MAX_FILES:
        errors.append(f"文件数 {len(files)} 超过上限 {MAX_FILES}")
    if total > MAX_TOTAL_BYTES:
        errors.append(f"总体积 {total/1048576:.2f} MB 超过上限 2 MB")
    for f in files:
        if f.stat().st_size > MAX_FILE_BYTES:
            errors.append(
                f"单文件 {f.relative_to(skill_dir)} = "
                f"{f.stat().st_size/1024:.0f} KB 超过 500 KB"
            )
    infos.append(f"文件数 {len(files)}/{MAX_FILES}, 合计 {total/1024:.1f} KB / 2048 KB")

    # 4. 凭据扫描
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:  # pragma: no cover
            warnings.append(f"无法读取 {f.relative_to(skill_dir)}: {exc}")
            continue
        for pat, label in SECRET_PATTERNS:
            if pat.search(text):
                errors.append(f"疑似凭据 {label} 出现在 {f.relative_to(skill_dir)}")

    # 4b. BOM 检测：GITHUB_URL.txt / JSON / YAML 带 BOM 会让平台解析失败
    BOM_CRITICAL = {".json", ".jsonl", ".yaml", ".yml", ".csv", ".toml"}
    for f in files:
        try:
            raw = f.read_bytes()[:3]
        except OSError:
            continue
        if raw == b"\xef\xbb\xbf":
            rel = f.relative_to(skill_dir)
            if f.name == "GITHUB_URL.txt" or f.suffix.lower() in BOM_CRITICAL:
                errors.append(f"文件带 UTF-8 BOM，会被平台按字面读入: {rel}")
            else:
                warnings.append(f"文件带 UTF-8 BOM: {rel}")

    # 5. SKILL.md frontmatter
    skill_md = skill_dir / "SKILL.md"
    if skill_md.is_file():
        head = skill_md.read_text(encoding="utf-8-sig", errors="ignore").lstrip()
        if not head.startswith("---"):
            errors.append("SKILL.md 缺少 YAML frontmatter（必须以下一行 --- 开头）")
        else:
            fm = head.split("---", 2)[1] if head.count("---") >= 2 else ""
            for key in ("name:", "description:"):
                if key not in fm:
                    errors.append(f"SKILL.md frontmatter 缺少 {key}")
            m = re.search(r"^name:\s*(\S+)", fm, re.M)
            if m and not re.fullmatch(r"[a-z0-9][a-z0-9-]*", m.group(1)):
                warnings.append(f"SKILL.md name 建议用 kebab-case: {m.group(1)}")

    # 6. SUBMISSION.md 三块
    sub = skill_dir / "SUBMISSION.md"
    if sub.is_file():
        body = sub.read_text(encoding="utf-8", errors="ignore")
        for h in ("好任务", "好作品", "好效果"):
            if h not in body:
                errors.append(f"SUBMISSION.md 缺少「{h}」小节")

    # 7. GITHUB_URL.txt 格式
    gh = skill_dir / "GITHUB_URL.txt"
    if gh.is_file():
        lines = [ln.strip() for ln in gh.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if not lines:
            errors.append("GITHUB_URL.txt 为空")
        elif not re.match(r"^https://github\.com/\S+/\S+", lines[0]):
            errors.append(f"GITHUB_URL.txt 第一行不是 github.com 链接: {lines[0][:80]}")

    return errors, warnings, infos


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="*", type=Path)
    ap.add_argument("--all", action="store_true", help="检查 repo 下所有含 SKILL.md 的目录")
    args = ap.parse_args()

    repo = Path(__file__).resolve().parent.parent
    targets = list(args.dirs)
    if args.all or not targets:
        targets = [p for p in sorted(repo.iterdir()) if (p / "SKILL.md").is_file()]

    if not targets:
        print("没有找到任何含 SKILL.md 的目录", file=sys.stderr)
        return 1

    failed = 0
    for d in targets:
        errors, warnings, infos = check_skill(d)
        state = "PASS" if not errors else "FAIL"
        print(f"\n=== [{state}] {d.name} ===")
        for i in infos:
            print(f"  info  : {i}")
        for w in warnings:
            print(f"  warn  : {w}")
        for e in errors:
            print(f"  ERROR : {e}")
        if errors:
            failed += 1

    print(f"\n{'='*50}\n{len(targets) - failed}/{len(targets)} 通过")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
