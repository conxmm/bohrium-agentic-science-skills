#!/usr/bin/env python3
"""把目录推到 GitHub —— 无需本地 git。

用 GitHub Contents API（逐文件上传/更新）。token 从环境变量 GITHUB_TOKEN 读取，
绝不写入仓库、提交包或任何被提交的文件。

用法:
    set GITHUB_TOKEN=ghp_xxx
    python docs/gh_push.py --dir <local-dir> --repo-owner conxmm \
        --repo-name bohrium-agentic-science-skills --branch main \
        --message "add skill" [--prefix path/in/repo]

--prefix 为空表示推到仓库根；传子目录名则推成仓库里的子目录。
幂等：已存在文件会先取 sha 再更新。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"
SKIP_DIRS = {"_selftest", ".git", "node_modules", "__pycache__", ".venv"}


def token() -> str:
    t = os.environ.get("GITHUB_TOKEN", "").strip()
    if not t:
        sys.exit("GITHUB_TOKEN 未设置：set GITHUB_TOKEN=ghp_xxx")
    return t


def req(method: str, url: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode() if payload is not None else None
    r = urllib.request.Request(url, data=data, method=method)
    r.add_header("Authorization", f"token {token()}")
    r.add_header("Accept", "application/vnd.github+json")
    r.add_header("User-Agent", "dsh-agent")
    if data is not None:
        r.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(r, timeout=90) as resp:
            body = resp.read().decode() or "{}"
            return resp.status, json.loads(body)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode() or "{}"
        try:
            return exc.code, json.loads(body)
        except json.JSONDecodeError:
            return exc.code, {"message": body}


def repo_url(owner: str, name: str, path: str = "") -> str:
    base = f"{API}/repos/{owner}/{name}/contents"
    return f"{base}/{path}" if path else base


def existing_sha(owner: str, name: str, path: str, branch: str) -> str | None:
    code, body = req("GET", f"{repo_url(owner, name, path)}?ref={branch}")
    if code == 200 and isinstance(body, dict):
        return body.get("sha")
    return None


def collect(root: Path) -> list[Path]:
    out: list[Path] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.relative_to(root).parts):
            continue
        out.append(p)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True, type=Path)
    ap.add_argument("--repo-owner", default="conxmm")
    ap.add_argument("--repo-name", default="bohrium-agentic-science-skills")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--message", default="sync")
    ap.add_argument("--prefix", default="")
    args = ap.parse_args()

    root = args.dir.resolve()
    if not root.is_dir():
        sys.exit(f"不是目录: {root}")

    files = collect(root)
    print(f"{len(files)} 个文件 -> {args.repo_owner}/{args.repo_name}@{args.branch}"
          f"{'/' + args.prefix if args.prefix else ''}")

    ok = fail = 0
    for f in files:
        rel = f.relative_to(root).as_posix()
        path = f"{args.prefix.strip('/')}/{rel}" if args.prefix.strip("/") else rel
        try:
            content = base64.b64encode(f.read_bytes()).decode()
        except OSError as exc:
            print(f"  READ FAIL {path}: {exc}")
            fail += 1
            continue

        payload = {"message": f"{args.message}: {path}",
                   "content": content, "branch": args.branch}
        sha = existing_sha(args.repo_owner, args.repo_name, path, args.branch)
        if sha:
            payload["sha"] = sha

        code, body = req("PUT", repo_url(args.repo_owner, args.repo_name, path), payload)
        if code in (200, 201):
            print(f"  ok   {path}")
            ok += 1
        else:
            print(f"  FAIL {path}: {code} {body.get('message', '')}")
            fail += 1

    print(f"\n成功 {ok} / 失败 {fail}")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
