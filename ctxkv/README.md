# ctxkv —— host 侧上下文预算与 checkpoint 调度器

独立于 DeepBuddy 主程序的 Python 包，负责在 host 侧做 token / KV 内存算账、
会话切段、checkpoint 生命周期管理，以及对 llama-server `/slots` 的调度编排。
**纯函数 + 传输抽象，全部测试离线可跑，默认不发任何真实网络请求。**

## 目录结构

| 文件 | 职责 |
| --- | --- |
| `budget.py` | token / KV 字节预算模型：还能吃多少 token、档位（ok / near_limit / over_budget）、是否落盘 / 重启 |
| `segmenter.py` | 长会话切段：system 前缀固定 + 增量段，消息边界下刀；前缀指纹 |
| `checkpoint.py` | checkpoint 簿记：命名编号、老化淘汰、磁盘 LRU 上限、slot 冲突登记 |
| `transport.py` | 传输抽象：`Transport` 接口 + `FakeTransport`（测试）+ `HttpTransport`（urllib，默认 disabled / dry_run，端口闸门） |
| `engine.py` | 编排：前缀复用 / save / restore / 失败回退重建 / 超预算截断 / slot 冲突处理 |
| `cli.py` | dry-run 命令行：喂一段会话长度序列，打印决策轨迹与预估内存 / 时间收益 |
| `tests/` | 离线单元测试（14 例） |

## 跑测试

在 `D:\DeepBuddy` 目录下：

```powershell
python -m unittest discover -s ctxkv\tests -v
```

单文件直跑：

```powershell
python ctxkv\tests\test_ctxkv.py
```

## dry-run 演示

```powershell
python -m ctxkv.cli --dry-run --tokens 12000,28000,46000,70000,96000
```

可选参数：`--ctx-size`、`--mem-mb`、`--kv-kb`、`--prefix-tokens`、
`--reuse-sec`（默认 4.7）、`--cold-sec`（默认 6.6）、`--keep-turns`。

## 接真实 server（默认不执行）

> 硬约束：主线程在 8080 做深度计时期间，**禁止**连接 8080 / 8099，
> 禁止启动 llama-server，禁止跑真实推理。以下步骤仅在端口空闲、需要联调时执行。

1. 确认 llama-server 已用对应 flag 启动（`--ctx-checkpoints`、`--kv-unified`、
   `--slot-save-path`、`--kv-mean-center` 等），监听一个**非 8080/8099** 端口。
2. 在代码里显式启用 HttpTransport：

```python
from ctxkv.transport import HttpTransport

tp = HttpTransport(host="127.0.0.1", port=8090)
tp.enable(host="127.0.0.1", port=8090)   # 显式 enable；8080/8099 仍被闸门拒绝
```

3. 把 `tp` 传给 `ContextEngine(...)`。`HttpTransport` 对应 server 接口：
   `GET /slots`、`POST /slots?action=save|restore|erase`。

如需连接 8080/8099，必须在 `enable(..., allow_ports=[8080])` 白名单显式放行，
否则 `PortNotAllowedError`。

## 与本机模型背景的对应

Ternary-Bonsai-2.5-27B（qwen35 混合架构：16 层全注意力 + 48 层 SSM），
`-ctk q4_0 -ctv q4_0`，实测 KV ≈ 36KB/token；262K 全量 KV ≈ 9.4GB。
前缀 28k 二次复用实测 4.7s，冷启动全量重建 6.6s——这两个数字在 `cli.py`
与 `engine.py` 中均为参数化默认值，可按实测覆盖。
