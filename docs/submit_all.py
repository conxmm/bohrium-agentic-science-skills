#!/usr/bin/env python3
"""九个 Skill 的提交编排：抽真实轨迹 -> 干净打包 -> 自查 -> dry-run -> 提交。

映射原则：每份提交携带**真正产出该作品的会话**的轨迹，不借用、不拼接、不编造。

用法:
    # 只看每个作品对应哪个会话、轨迹质量如何（不提交）
    python docs/submit_all.py --plan

    # 抽轨迹 + 打包 + 自查 + dry-run（仍然不提交，验证整条链路）
    python docs/submit_all.py --prepare

    # 真正提交（需 PLAYGROUND_TOKEN）
    python docs/submit_all.py --submit --only a0e888fa
    python docs/submit_all.py --submit --all
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        pass

WORK = Path(r"C:\Users\Lenovo\Desktop\bohrium_work")
REPO = WORK / "repo"
TRACES = WORK / "_traces"
SESSIONS = Path(r"C:\Users\Lenovo\.dsh\sessions")
SESS_DIR = SESSIONS / "--C-Users-Lenovo-Documents-deepseek-harness-default-workspace--"

NODE = Path.home() / ".dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node.exe"
CLI = WORK / "cli/package/dist/index.js"
PY = sys.executable

# skill 目录 -> (challenge_id, 产出该作品的会话 id, 人类可读负责人)
PLAN = {
    "a0e888fa-cleansing":      ("challenge-a0e888fa", "4c96d67f-0efd-4939-bfd5-aa09e0522f29", "analyst-team"),
    "c0e1e220-statistics":     ("challenge-c0e1e220", "4c96d67f-0efd-4939-bfd5-aa09e0522f29", "analyst-team"),
    "9562cc8d-visualization":  ("challenge-9562cc8d", "4c96d67f-0efd-4939-bfd5-aa09e0522f29", "analyst-team"),
    "6aefb2fd-multistep":      ("agent-6aefb2fd",     "4c96d67f-0efd-4939-bfd5-aa09e0522f29", "analyst-team"),
    "c6011c12-series-style":   ("challenge-c6011c12", "44a6e8b5-b445-46db-86fa-a609047eb756", "figure-team"),
    "f2630d48-label-typeset":  ("challenge-f2630d48", "44a6e8b5-b445-46db-86fa-a609047eb756", "figure-team"),
    "c7b80f0d-paper2ppt":      ("ppt-c7b80f0d",       "a93d1580-e0af-44c5-baa2-64098eeab4e7", "slides-team"),
    "6ad93034-ppt-edit":       ("ppt-6ad93034",       "a93d1580-e0af-44c5-baa2-64098eeab4e7", "slides-team"),
    "710fbc72-template-adapt": ("ppt-710fbc72",       "a93d1580-e0af-44c5-baa2-64098eeab4e7", "slides-team"),
}


def skill_dirs(only: str | None = None) -> list[str]:
    names = list(PLAN)
    if only:
        names = [n for n in names if only in n]
    return [n for n in names if n]


def extract_trace(skill: str, force: bool = False) -> Path | None:
    _, sid, _ = PLAN[skill]
    out = TRACES / f"{skill}.json"
    if out.is_file() and not force:
        return out
    sess = SESS_DIR / sid
    if not sess.is_dir():
        print(f"  ! 会话不存在: {sess}")
        return None
    proc = subprocess.run(
        [str(NODE), str(REPO / "docs/extract_trace.js"),
         "--session", str(sess), "--out", str(out),
         "--model", "deepseek-v4.1-flash"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError:
        print(f"  ! 抽轨迹失败: {proc.stdout[:200]} {proc.stderr[:200]}")
        return None
    flag = "OK " if info.get("valid") else "!! "
    print(f"  {flag}trace: steps={info['total_steps']} "
          f"thought={info['long_thoughts']} pair={info['paired_tool_calls']} "
          f"cost=${info['total_cost_usd']:.4f}")
    if info.get("failures"):
        for f in info["failures"]:
            print(f"      failure: {f}")
    return out


def package(skill: str) -> Path | None:
    proc = subprocess.run(
        [PY, str(REPO / "docs/package_skill.py"), "--dir", skill],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    sys.stdout.write(proc.stdout)
    staged = WORK / "_staging" / skill
    if proc.returncode != 0:
        print(f"  ! 打包/自查未通过 (rc={proc.returncode})")
        return None
    return staged if staged.is_dir() else None


def submit(skill: str, staged: Path, trace: Path, dry_run: bool) -> int:
    challenge_id = PLAN[skill][0]
    cmd = [
        str(NODE), str(CLI), "submit",
        "--challenge-id", challenge_id,
        "--outputs", str(staged),
        "--trace", str(trace),
        "--model", "deepseek-v4.1-flash",
        "--harness", "deepseek-harness",
        "--bundle-out", str(WORK / "_staging" / f"{skill}.zip"),
    ]
    if dry_run:
        cmd.append("--dry-run")
    env = dict(os.environ)
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)
    # 只打印摘要，完整 JSON 落盘
    log = WORK / "_staging" / f"{skill}.submit.json"
    log.write_text(proc.stdout or proc.stderr, encoding="utf-8")
    try:
        res = json.loads(proc.stdout)
    except json.JSONDecodeError:
        print(f"  ! 提交输出非 JSON: {proc.stdout[:300]} {proc.stderr[:300]}")
        return proc.returncode or 1
    if res.get("status") == "dry_run":
        steps = res.get("trace_steps") or []
        print(f"  dry-run ok: bundle={res.get('bundle_bytes', 0)} B, "
              f"steps={len(steps)}, sha={str(res.get('bundle_sha256'))[:12]}")
    else:
        print(f"  submit: {json.dumps({k: res.get(k) for k in ('status','attempt_id','attemptId','challenge_id') if res.get(k) is not None}, ensure_ascii=False)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--prepare", action="store_true")
    ap.add_argument("--submit", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--only", default=None)
    ap.add_argument("--force-trace", action="store_true")
    args = ap.parse_args()

    only = None if args.all else args.only
    names = skill_dirs(only)

    if args.plan:
        print(f"{'skill':<28} {'challenge':<20} {'owner':<14} 状态")
        for n in names:
            cid, sid, owner = PLAN[n]
            d = REPO / n
            has = (d / "SKILL.md").is_file()
            sub = (d / "SUBMISSION.md").is_file()
            gh = (d / "GITHUB_URL.txt").is_file()
            state = "ready" if (has and sub and gh) else "wip(" + ",".join(
                [x for x, ok in (("SKILL", has), ("SUBMISSION", sub), ("GITHUB_URL", gh)) if not ok]) + ")"
            print(f"{n:<28} {cid:<20} {owner:<14} {state}")
        return 0

    if not args.prepare and not args.submit:
        ap.print_help()
        return 2

    TRACES.mkdir(exist_ok=True)
    (WORK / "_staging").mkdir(exist_ok=True)
    failures: list[str] = []

    for n in names:
        print(f"\n{'=' * 66}\n[{n}] -> {PLAN[n][0]}  ({PLAN[n][2]})")
        d = REPO / n
        if not (d / "SKILL.md").is_file():
            print("  跳过：还没有 SKILL.md")
            failures.append(n)
            continue
        trace = extract_trace(n, force=args.force_trace)
        if not trace:
            failures.append(n)
            continue
        staged = package(n)
        if not staged:
            failures.append(n)
            continue
        rc = submit(n, staged, trace, dry_run=not args.submit)
        if rc != 0:
            failures.append(n)

    print(f"\n{'=' * 66}")
    done = len(names) - len(failures)
    print(f"{done}/{len(names)} 完成")
    if failures:
        print("未完成: " + ", ".join(failures))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
