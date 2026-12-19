# -*- coding: utf-8 -*-
"""List all imports (incl. nested function imports) of selected root modules."""
import ast, sys, os
ROOT = r"D:\DeepBuddy"
MODS = ["runtime.py", "swarm.py", "mcp_client.py", "components.py", "component_tool.py",
        "bot_channel.py", "app_updater.py", "computer_tools.py", "model_providers.py",
        "remote_control.py", "agent_loop.py", "tool_registry.py", "tool_args.py",
        "fc_protocol.py", "ctx_budget.py"]
for name in MODS:
    p = os.path.join(ROOT, name)
    if not os.path.exists(p):
        print(f"-- missing {name}")
        continue
    tree = ast.parse(open(p, encoding="utf-8").read())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for n in node.names:
                mods.add(n.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    third = sorted(m for m in mods if m not in set(sys.stdlib_module_names))
    print(f"{name}: {', '.join(third) if third else '(stdlib only)'}")
