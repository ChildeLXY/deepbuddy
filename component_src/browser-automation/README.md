# 浏览器自动化（browser-automation）v1.3.0

基于 Playwright 的可被模型真实调用的浏览器工具集。后台单线程 + 命令队列，整个进程复用一个持久化 Chromium 上下文；默认无头（headless）运行，不弹窗、不抢前台焦点。

## 功能

- `tool_browser_open`：打开网址（支持 http/https/file/data: 协议），返回标题与当前地址。
- `tool_browser_extract`：提取页面正文或指定选择器内文本，可截断。
- `tool_browser_click`：按 CSS 选择器或可见文字点击元素。
- `tool_browser_type`：在输入框填充或键盘输入，可清空、可回车。
- 其余：截图、下载、滚动、按键、前进/后退、标签页切换、等待、关闭页面。
- `shutdown_browser()`：测试/退出前调用，关闭浏览器并释放后台线程。

## 申请权限

- `browser.control`：启动、控制浏览器窗口与页面操作。
- `network.access`：访问网页、触发页面下载等网络请求。

## 随包携带的依赖（vendor/）

- `playwright` 1.65.2（Python 侧 + 驱动 Node 脚本；`driver/node.exe` 为 UPX 压缩版 Node）。
- `greenlet` 3.5.6（Playwright 运行时必需的协程切换扩展）。
- `typing_extensions`（随包携带保险）。

组件入口在文件顶部完成 `sys.path` 自举：仅把组件目录与 `vendor/` 加入模块搜索路径，不依赖安装 DeepBuddy 的 Python 环境中的 site-packages。

## 浏览器二进制如何准备（重要）

**浏览器本体（Chromium）不在本组件包内**，包内只包含 Playwright 驱动与 Node 运行时。首次使用前需要在本机准备好浏览器：

1. **默认安装方式（推荐）**：在已装好 Playwright 的 Python 环境执行
   `python -m playwright install chromium`，浏览器会安装到用户目录 `%LOCALAPPDATA%\ms-playwright`（本机对应 `chromium-1255` 与 `chromium_headless_shell-1255`）。
2. **指定已有浏览器目录**：设置环境变量 `PLAYWRIGHT_BROWSERS_PATH` 指向已安装浏览器的父目录（即目录下应能看到 `chromium-XXXX` 一类子目录）。
3. 若本机既无 Chromium 也未设置该环境变量，启动浏览器会报错，中文提示会引导安装/配置。

## 已知限制

- 浏览器会话目录默认放在工作目录下的 `browser_profile/`（持久化登录态、cookie）；多任务共用同一份登录态。
- 当前入口默认使用 Playwright 自带 Chromium；未暴露切换到系统 Edge（`channel="msedge"`）的参数。
- 下载文件默认保存到工作目录；文件名做了 Windows 安全字符清洗。
- 后台线程内的 Playwright 调用有 15–45 秒超时；长页面加载需在调用参数里适当放宽 `timeout`。
- 组件不包含浏览器更新机制；浏览器版本与 Playwright 驱动版本不匹配时，需重新执行 `playwright install chromium`。
- 无头模式下部分依赖多媒体/摄像头/扫码的站点不可用；需要肉眼操作或扫码登录时，可在调用 `browser_open` 时传 `visible: true` 切到可见窗口。
