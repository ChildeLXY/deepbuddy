# DeepBuddy V1.5.0 官方组件包 · 制作约定（所有子任务必读）

## 0. 环境与红线

- 机器：Windows，本机执行。Python：`D:\本地部署大肥鱼环境\venv312\Scripts\python.exe`（3.12，site-packages 在 `D:\本地部署大肥鱼环境\venv312\Lib\site-packages`）。
- 工作区：`D:\DeepBuddy`（当前 `APP_VERSION=1.5.0-preview`）。
- **只读、绝不修改**：
  - `F:\DeepBuddy发布包\v1.4.0-完全体-源码`（v1.4.0 基线快照及 zip、SHA256SUMS.txt）
  - `F:\DeepBuddy发布包\v1.4.0`（已发布 EXE）
  - `F:\DeepBuddy-Rust`（Rust 源码与产物，只读引用）
- **不要修改的其他子任务/公共文件**：`deepbuddy.py`、`components.py`、`component_tool.py`、`ui.html`、`component_repo\entries.json`、`dist_components\index.json`、`test_components*.py`、其他组件的 `component_src\<id>`、`dist_components\entries\<其他id>.json`、`dist_components\packages\<其他id>-*.zip`、`component_tests\test_component_<其他id>.py`、`component_reports\<其他id>.json`。
- **不联网上传、不 git push / 不提交 gitee / github、不打包 EXE、不执行会弹出窗口或抢前台焦点的程序**。所有后台/子进程加 `CREATE_NO_WINDOW`/无窗口方式，测试中不要真的开浏览器可见窗口（Playwright 只用 headless）。
- 可以修改你自己组件的根目录模块（如 `D:\DeepBuddy\voice_input.py`）仅当确有必要，并且保持 `component_src\<id>\<entry>` 与之一致；不确定时只改组件副本，把需要的根目录改动写进 `component_reports\<id>.json` 的 `root_changes_needed`。
- 不读取/不输出用户个人配置、密钥、会话文件内容。

## 1. 交付物（每个组件独立、路径固定）

| 交付物 | 路径 |
|---|---|
| 组件源目录 | `D:\DeepBuddy\component_src\<id>\` |
| 组件 zip | `D:\DeepBuddy\dist_components\packages\<id>-<version>.zip` |
| 索引条目 json | `D:\DeepBuddy\dist_components\entries\<id>.json` |
| 组件测试脚本 | `D:\DeepBuddy\component_tests\test_component_<id>.py` |
| 组件报告 | `D:\DeepBuddy\component_reports\<id>.json` |

## 2. 组件源目录结构（打包后原样解压到 `components/packages/<id>/<version>/`）

```
component_src/<id>/
├── component.json      # {"id":"<id>","version":"<version>","name":"<中文名>","entry":"<入口>"}
├── <entry 文件>         # 入口（.py 或 .exe），必须在根目录
├── vendor/             # 可选：随包携带的第三方 Python 依赖（整包复制，去掉 __pycache__ / *.pyc）
├── runtime/            # 可选：随包二进制运行时（ffmpeg / llama-server 等）
├── README.md           # 中文说明：用途、权限、依赖、离线模型/浏览器如何准备、已知限制
└── ...                 # 组件自身资源
```

要求：
1. `component.json` 的 `id`、`version` 必须与条目 json 一致（`components.py` 安装时会核对，不一致直接拒绝安装）。
2. 入口文件必须存在且位于根目录。`.py` 入口在文件顶部自举 `sys.path`：把自己的目录和 `vendor/`（存在时）插到 `sys.path` 最前面，使 `import <入口模块>` 后内部 `import` 能找到 vendor 里的包，**不依赖 venv 的 site-packages**。
3. 第三方依赖整目录复制进 `vendor/`（例如 `vendor/PIL`、`vendor/pptx`、`vendor/playwright`），去掉 `__pycache__`、`*.pyc`、`*.pyo`、`.dist-info`（不需要的）、测试目录，控制体积。Windows 上有 DLL 的包（numpy、PIL、lxml、ctranslate2 等）必须实测：在**隔离 sys.path** 的子进程里能成功 import 并工作。
4. 体积/文件数上限（`components.py` 解压保护）：文件数 < 20000，解压后总大小 < 2 GB。压缩包目标 ≤ 150 MB（硬上限 250 MB），超了要裁剪/换 UPX 资产。
5. 所有面向用户的报错用中文、可操作（告诉用户缺什么、去哪装/怎么修），不抛裸 traceback 给模型或界面。

## 3. 打包（必须用 component_tool.py，不要手写 zip）

```powershell
$py = "D:\本地部署大肥鱼环境\venv312\Scripts\python.exe"
& $py D:\DeepBuddy\component_tool.py pack `
  --src D:\DeepBuddy\component_src\<id> `
  --id <id> --name "<中文名>" --version <version> --entry <入口文件名> `
  --summary "<一句话简介>" --category <audio|browser|media|office|model|kernel> `
  --permissions "<p1,p2>" --min-app 1.5.0 --notes "<说明>" `
  --out D:\DeepBuddy\dist_components\packages\<id>-<version>.zip `
  --entry-json D:\DeepBuddy\dist_components\entries\<id>.json
```

- 打包后记录：zip 大小（bytes）、sha256、文件数、解压后总大小。
- 不要手改 zip 或 entry json 里的 size/sha256/urls；`entries.json` 的汇总重建由主任务统一做。
- 重跑 `pack` 前先删旧 zip 也可以（pack 会覆盖）。同一源目录重复打包得到同一 sha256（zip 时间戳固定）。

## 4. 测试要求（验收硬门槛）

测试脚本 `component_tests\test_component_<id>.py`，风格对齐 `test_components.py`：纯 Python 脚本，`check(name, cond, detail="")` 记录，`main()` 末尾打印 `N passed, M failed`，返回 0/1。至少覆盖：

1. **打包产物校验**：zip 存在、sha256 与 entry json 一致、`component.json` 存在且 id/version 匹配、入口存在、文件数/解压大小在限制内、无 `__pycache__`/`*.pyc`。
2. **真实安装链路**：用 `components.ComponentManager`（临时目录 + 本地 `fetcher` 回调或本地 HTTP 服务）安装该 zip → `active_path(id)` 指向正确目录 → `verify_integrity(id)` 通过 → `gate(id)` 返回已安装。
3. **隔离加载（核心）**：把 zip 解压到临时目录，起子进程，构造**剔除 site-packages** 的 `sys.path`，只加 `<dir>` 和 `<dir>/vendor`，`import <入口模块>` 成功。
4. **真实功能调用**：在隔离环境里实际执行入口模块的公开 API（不是只 import），断言输出/文件/返回值正确；至少覆盖正常路径 + 1 个错误路径（中文报错）。
5. **不回归**：确认 `D:\DeepBuddy\<原模块>` 原有公开函数签名与行为未被破坏（如该组件对应根目录模块）。

测试必须亲手跑通并全绿；失败就修到通过。测试输出保存到 `component_reports\<id>.tests.log`（可另存），最终回复里贴出 `N passed, M failed`。

## 5. 组件报告 `component_reports\<id>.json`

```json
{
  "id": "voice-input", "version": "1.1.0", "name": "离线语音识别",
  "zip": "D:\\DeepBuddy\\dist_components\\packages\\voice-input-1.1.0.zip",
  "size": 12345678, "sha256": "...", "file_count": 123, "unpacked_size": 23456789,
  "entry": "voice_input.py", "permissions": ["audio.capture", "model.infer"],
  "depends": [], "vendored": ["faster_whisper-1.x", "ctranslate2-4.x", "..."],
  "tests": {"passed": 12, "failed": 0, "log": "component_reports/voice-input.tests.log"},
  "not_bundled": ["Whisper 模型权重（首次使用需下载或放置）"],
  "limitations": ["..."],
  "root_changes_needed": []
}
```

## 6. 最终回复格式（给主任务汇总用）

不超过 400 字：组件 id/版本、zip 路径与大小、sha256 前 12 位、测试 `N passed, M failed`、vendored 清单、已知限制/未覆盖的真实场景、是否修改了根目录模块。