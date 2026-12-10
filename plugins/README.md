# DeepBuddy 模型插件（仿 DSH 插件市场三件套）

参考 DSH 插件实现，把三类“反代”能力接进 DeepBuddy：

| 前缀 | 插件 | 参考的 DSH 插件 | 说明 |
| --- | --- | --- | --- |
| `wb/` | WorkBuddy | `dsh-connect-workbuddy` | 复用本机 WorkBuddy 登录态，直连官方 /v2/chat/completions |
| `db/` | 豆包 | `dsh-connect-doubao` | 复用浏览器扫码登录态，直连 www.doubao.com/chat/completion |
| `free/` | 免费模型 | `dsh-our-free-model` | OpenCode Zen 公共免费通道（免 Key） |

## 结构

- `gateway.py`：本机 11436 的 Ollama 协议网关（/api/tags、/api/chat）
- `workbuddy.py` / `doubao.py` / `free_models.py`：三个 provider
- `login_doubao.js`：豆包扫码登录助手（Edge + CDP，一次性）
- `state/`：登录态、模型缓存、网关日志（不要外传）

## 用法

1. DeepBuddy 启动后会自动把网关拉起来（pythonw，无黑窗），模型下拉框里出现 `#plugin` 结尾的模型。
2. 豆包首次使用要扫码：

   ```
   node D:\DeepBuddy\plugins\login_doubao.js
   ```

   弹出的 Edge 窗口里用手机豆包扫码，登录态会写进 `state/doubao_cookies.json`。
3. 自检：

   ```
   python D:\DeepBuddy\plugins\doctor.py
   ```

## 注意

- WorkBuddy 凭据来自本机 DSH 的 vault 明文缓存；如果换号，先在 WorkBuddy 桌面端重新登录、并在 DSH 里刷新一次。
- 免费模型通道受 OpenCode Zen 的每日免费额度限制，429 时会给出人话提示。
- 豆包登录态是浏览器 Cookie，等同于账号会话，只放在本机 `state/`，不要提交到仓库。
