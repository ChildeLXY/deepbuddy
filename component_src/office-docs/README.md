# Office 文档处理（office-docs）· 1.0.0

DeepBuddy V1.5.0 官方可选组件：在本地生成与读取 Word / PowerPoint / Excel 文档，不联网、不调用云端服务。

## 功能

| 接口 | 作用 |
|---|---|
| `write_docx(args, base_dir)` | 新建 `.docx`：标题 / 段落 / 要点 / 分节；覆盖前自动备份为 `.dbak`；生成后做合法包校验 |
| `append_docx(args, base_dir)` | 向已有 `.docx` 尾部追加段落（长文档分节续写）；目标不存在时自动新建 |
| `write_pptx(args, base_dir)` | 生成 `.pptx`：深色/浅色主题、封面页、内容页、章节页、要点卡片、备注 |
| `write_xlsx(args, base_dir)` | 生成 `.xlsx`：单表简写（`headers` + `rows`）或多表 `sheets`，可设列宽 |
| `read_docx(path)` | 读取 `.docx` 段落文本 |
| `read_pptx(path)` | 读取 `.pptx` 各页文本 |
| `read_xlsx(path)` | 读取 `.xlsx` 各表单元格文本 |

## 参数约定

- 路径：`path` 可为相对路径（相对 `base_dir` 工作目录）或绝对路径；`.docx / .pptx / .xlsx` 后缀自动补全。
- Word 内容：`title` + `paras`（简单文档），或 `sections`（分章文档，每节可含 `heading/paras/bullets`），也可只给 `content` 纯文本。
- PPT：`slides` 数组，每页 `title / subtitle / bullets / paras / image / notes / layout`。
- Excel：`sheets: [{name, headers, rows, widths}]`；简写时直接给 `headers`、`rows`。

## 权限

- `file.read`：读取已有 Office 文档文本。
- `file.write`：在工作目录下生成文档。

## 自带依赖（vendor）

组件目录 `vendor/` 已随包携带：`python-docx 1.2.0`、`python-pptx 1.0.2`、`lxml 6.1.3`、`Pillow 13.0.0`、`XlsxWriter 3.3.4`、`typing_extensions 4.16.0`，无需安装、不依赖主环境的 site-packages。

## 已知限制

- 读取接口只提取文本，不还原表格样式、图片、批注与公式；公式单元格取缓存值。
- 图片插入仅支持本机已存在的图片文件；AVIF 等冷门格式受 Pillow 编译支持范围限制。
- 中文排版依赖系统字体（微软雅黑 / 黑体 / 等线），在无中文字体的环境里可能回退到默认字体。
- 不生成 .doc（旧二进制格式）、不做文档加密与密码保护。
