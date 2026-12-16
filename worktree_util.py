# -*- coding: utf-8 -*-
"""
DeepBuddy · git 工作副本（worktree）
=====================================
参考 openai/codex 的 worktree 隔离思路（Apache-2.0，独立实现）：
改代码前先开一份独立工作副本（git worktree），agent 在副本里折腾；
搞砸了直接删副本，用户原来的工作区一点没动。

只依赖系统里的 git 命令；不是 git 仓库时明确返回错误，不自动 git init。
"""

import os
import shutil
import subprocess
import time

__all__ = ["is_repo", "repo_root", "create", "list_worktrees", "remove"]


_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _git(args, cwd, timeout=60):
    try:
        p = subprocess.run(["git"] + list(args), cwd=cwd,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, creationflags=_NO_WINDOW)
        out = p.stdout.decode("utf-8", "replace").strip()
        err = p.stderr.decode("utf-8", "replace").strip()
        return p.returncode, out, err
    except FileNotFoundError:
        return 127, "", "系统里没有找到 git 命令"
    except Exception as e:
        return 1, "", str(e)


def is_repo(path):
    if not path or not os.path.isdir(path):
        return False
    code, out, _ = _git(["rev-parse", "--is-inside-work-tree"], path, timeout=20)
    return code == 0 and out.strip().lower() == "true"


def repo_root(path):
    if not path or not os.path.isdir(path):
        return ""
    code, out, _ = _git(["rev-parse", "--show-toplevel"], path, timeout=20)
    return os.path.normpath(out) if code == 0 and out else ""


def _slug(name):
    s = "".join(ch if (ch.isalnum() or ch in "-_.") else "-" for ch in str(name or ""))
    return s.strip("-._")[:40] or "task"


def create(repo, name=None, base_dir=None):
    """在 repo 的当前 HEAD 上开一份 detached 工作副本。

    @returns {"ok": bool, "path": 副本目录, "repo": 仓库根, "message": 文本}
    """
    repo = os.path.abspath(str(repo or ""))
    root = repo_root(repo)
    if not root:
        return {"ok": False, "path": "", "repo": repo,
                "message": "错误：%s 不是 git 仓库（先 git init 或换一个目录）" % repo}
    if not base_dir:
        base_dir = os.path.join(os.path.dirname(root), "_deepbuddy_worktrees")
    os.makedirs(base_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    label = _slug(name) if name else os.path.basename(root)
    dest = os.path.join(base_dir, "%s-%s" % (label, stamp))
    n = 1
    while os.path.exists(dest):
        n += 1
        dest = os.path.join(base_dir, "%s-%s-%d" % (label, stamp, n))
    code, out, err = _git(["worktree", "add", "--detach", dest, "HEAD"], root, timeout=120)
    if code != 0:
        return {"ok": False, "path": "", "repo": root,
                "message": "错误：创建 worktree 失败：%s" % (err or out)[:400]}
    return {"ok": True, "path": os.path.normpath(dest), "repo": root,
            "message": ("已创建独立工作副本（基于当前 HEAD，detached）：\n%s\n"
                        "接下来改代码请都在这个目录里做；搞砸了直接 worktree remove，"
                        "原工作区不受影响。" % os.path.normpath(dest))}


def list_worktrees(repo):
    root = repo_root(repo)
    if not root:
        return {"ok": False, "worktrees": [],
                "message": "错误：%s 不是 git 仓库" % repo}
    code, out, err = _git(["worktree", "list", "--porcelain"], root, timeout=30)
    if code != 0:
        return {"ok": False, "worktrees": [],
                "message": "错误：读取 worktree 列表失败：%s" % (err or out)[:400]}
    items = []
    cur = {}
    for ln in out.splitlines():
        if ln.startswith("worktree "):
            if cur:
                items.append(cur)
            cur = {"path": ln[len("worktree "):].strip()}
        elif ln.startswith("HEAD "):
            cur["head"] = ln[len("HEAD "):].strip()[:12]
        elif ln.startswith("branch "):
            cur["branch"] = ln[len("branch "):].replace("refs/heads/", "").strip()
        elif ln.strip() == "detached":
            cur["detached"] = True
    if cur:
        items.append(cur)
    lines = ["%s  %s%s" % (it.get("path"),
                           it.get("branch") or "(detached)",
                           "  ← 主工作区" if os.path.normpath(it.get("path", ""))
                           == os.path.normpath(root) else "")
             for it in items]
    return {"ok": True, "worktrees": items,
            "message": "当前仓库的 worktree：\n" + "\n".join(lines)}


def remove(repo, dest, force=False):
    root = repo_root(repo)
    if not root:
        return {"ok": False, "message": "错误：%s 不是 git 仓库" % repo}
    dest = os.path.abspath(str(dest or ""))
    if not dest or os.path.normpath(dest) == os.path.normpath(root):
        return {"ok": False, "message": "错误：不能移除主工作区"}
    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(dest)
    code, out, err = _git(args, root, timeout=120)
    if code != 0 and force and os.path.isdir(dest):
        # git 有时因锁文件/未跟踪内容拒绝，强制模式兜底：删目录 + prune
        try:
            shutil.rmtree(dest)
        except Exception:
            pass
        _git(["worktree", "prune"], root, timeout=30)
        if not os.path.isdir(dest):
            code, out, err = 0, "", ""
    if code != 0:
        return {"ok": False,
                "message": "错误：移除 worktree 失败：%s" % (err or out)[:400]}
    return {"ok": True, "message": "已移除工作副本：%s（原工作区未受影响）" % dest}