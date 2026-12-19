# -*- coding: utf-8 -*-
"""Scan root-level *.py files (excluding tests / backups) and list third-party imports.
Read-only helper for the spec-slim decision. Run with venv python, no window.
"""
import ast
import os
import sys

ROOT = r"D:\DeepBuddy"
LOCAL = {
    "agent_loop", "cmd_guard", "ctx_budget", "tool_args", "fc_protocol",
    "sandbox_policy", "tool_registry", "mcp_client", "media_tools",
    "browser_tools", "computer_tools", "loop_guard", "workspace_monitor",
    "swarm", "runtime", "apply_patch", "project_doc", "execpolicy", "rollout",
    "worktree_util", "remote_control", "bot_channel", "app_updater",
    "voice_input", "components", "component_tool", "model_providers",
    "workspace_monitor", "worktree_util", "project_doc", "ctx_budget",
}
STD = set(sys.stdlib_module_names)

third = {}
for name in os.listdir(ROOT):
    if not name.endswith(".py"):
        continue
    if name.startswith("test_") or ".bak" in name or name.endswith(".py.bak"):
        continue
    path = os.path.join(ROOT, name)
    try:
        tree = ast.parse(open(path, encoding="utf-8").read())
    except Exception as e:
        print(f"PARSE FAIL {name}: {e}")
        continue
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for n in node.names:
                mods.add(n.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                mods.add(node.module.split(".")[0])
    for m in sorted(mods):
        if m in STD or m in LOCAL:
            continue
        third.setdefault(m, []).append(name)

for m in sorted(third):
    print(f"{m:24s} <- {', '.join(sorted(set(third[m])))}")
