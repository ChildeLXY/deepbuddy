# DeepBuddy v1.3.2 架构说明（自研实现）

本文件说明 DeepBuddy v1.3.2 三个核心自研模块的设计与实现，全部代码位于本仓库：

## 1. 蜂群 v4 编排引擎（`swarm.py` + `deepbuddy.py: tool_swarm`）

```
主 Agent
  └─ swarm 工具调用
       ├─ Planner：未显式提供 roles 时，调用规划模型拆解 2–6 个带 depends_on 的子 Agent
       ├─ DAG 拓扑分层：plan_levels() 把角色排成依赖波次（含成环兜底）
       ├─ 波次并发：每个波次独立线程池并发，子 Agent 独立上下文
       │    └─ 下游角色自动获得上游角色结果摘要（最多 1100 字符/上游）
       ├─ 质量审计 Agent：只读工具（list_dir / read_file / grep / glob），
       │    最多 4 次工具调用，逐项核对子 Agent 声称的改动与验证证据
       └─ 汇总裁决：综合子 Agent 结果 + 审计意见，输出 Markdown 四段式：
            结论 / 冲突与裁决 / 验证情况 / 下一步
```

关键实现点：

- `_norm_roles()` 解析 `name / focus / icon / mode / depends_on`，把依赖名字或 id 统一解析为 `a1..aN`，忽略未知依赖与自依赖。
- `plan_levels()` 拓扑分层；发现循环依赖时选择未满足依赖最少的角色破环，保证任务一定推进。
- `_one()` 是子 Agent 的统一执行内核：系统提示词、工具白名单、思考轮次记录、工具参数摘要与完整参数、结果预览、改动文件提取、置信度解析（`置信度：高/中/低` → `high/medium/low`）。
- `_verify()` 复用 `_one()`，但角色标记为 `auditor=True`，工具白名单强制只读、调用上限 `MAX_AUDITOR_CALLS=4`；通过 `_cap` 把内部 `swarm_agent_step` 实时转换为 `swarm_verify_step` 事件。
- `run()` 返回兼容的四元组 `(items, wall, merged, merge_secs)`；`verify=False` 默认关闭审计（兼容旧调用），`tool_swarm` 默认开启审计（`verify=true`）。
- 事件流：`swarm`（角色、波次、是否自动规划、是否审计）→ `swarm_wave` → `swarm_agent_start/step/done` → `swarm_verify_start/step/done` → `swarm_result` → `swarm_merge`。
- 前端 `ui.html`：蜂群卡片显示流水线（规划 → 波次 1…N → 质量审计 → 汇总裁决）、每个角色的波次 / 上游依赖 / 置信度 / 改动文件 / 执行明细；执行图谱 v4 按波次分层、绘制依赖边（`gedge dep`）与独立质量审计节点，最终答复与汇总裁决使用安全 Markdown 渲染。

## 2. 上下文管理架构（`ctx_budget.py`）

`ContextManager` 是 V1.3.2 起统一的上下文预算管理器，每次模型调用前执行四级流水线：

1. **token 计量与动态预算**：`estimate_text / count_tokens / ctx_budget`，预算 = 模型窗口 − 工具 schema 预留 − 输出保留（下限 2000）。
2. **旧工具结果老化**：`age_tool_results()` 保留最近 `AGE_KEEP_TAIL=6` 条原文，更早且超过 1400 字符的工具结果折叠为中段省略标记，保留头 760 / 尾 300 字符；不改角色与 tool 配对结构。
3. **确定性工作记忆账本 + 安全裁剪**：`trim_messages()` 在 tool-pairing 安全边界下刀；`build_ledger()` 从被裁掉的历史里提取操作步骤、改动文件、错误与最近问题，做成「已做过的事」摘要附在保留消息之前。
4. **多轮历史压缩**：`compact_history()` 保留最近 `keep_turns=4` 轮原文，更早轮次压成「更早对话摘要」并合并进首条保留的 user 消息；预算充足时原样返回。

诊断：

- `ContextManager.snapshot()` 输出 `compactions / aged / aged_steps / saved_tokens / dropped_tokens / raw_used / last_used / peak_used / budget / window / messages`。
- `usage_breakdown()` 按 `system / user / assistant / tool` 角色拆分 token，供 `Api.context_info` 与前端上下文面板展示。
- `deepbuddy.py` 的原生工具循环与 JSON 循环、`agent_loop.py` 均已接入 `ContextManager`。

## 3. 液态玻璃前端与安全 Markdown（`ui.html`）

- `<style id="liquid-glass">` 定义浅色 / 深色两套 `--glass-*` 与 `--liquid-*` 变量，`body::before` 提供环境光；对侧栏、面板、聊天输入卡片、浮层、蜂群卡片、执行图谱、模型弹窗统一应用背板模糊（`backdrop-filter: blur() saturate()`）、高光边框与内阴影，并保留 `burst` 主题与 `prefers-reduced-transparency` 降级。
- `mdInline / mdToHtml` 是自研安全 Markdown 渲染器：先对原文做 HTML 转义，再解析代码块、表格、标题、列表、引用、链接与粗斜体，杜绝直接插入未转义 HTML。
- 执行图谱 v4 的 `gvOnEvent` 接入全部蜂群 v4 事件，自动适配视图（用户手动缩放/拖拽后不再抢镜头），侧栏展示完整 Markdown 最终答复、审计结论与汇总裁决。