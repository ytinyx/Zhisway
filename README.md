# Zhisway

Zhisway 是一个 Python 终端编程助手。第一阶段用 Textual 提供启动选模、多轮流式对话、回应计时和 Markdown 显示。

## 配置与启动

先克隆仓库，或下载仓库 ZIP 并解压。以下步骤以 Windows PowerShell 和 DeepSeek 为例。

### 1. 安装 uv

如果电脑上有 WinGet，可以用下面的命令安装 uv。其他安装方式见 [uv 官方安装说明](https://docs.astral.sh/uv/getting-started/installation/)。

```powershell
winget install --id=astral-sh.uv -e
```

安装后重新打开 PowerShell，运行 `uv --version` 确认 uv 可用。项目需要 Python 3.12 或更新版本。如果需要安装 Python，可运行 `uv python install 3.12`。

### 2. 复制配置模板

把下面的路径换成实际的源码目录。进入包含 `pyproject.toml` 和 `uv.lock` 的那一层，再创建本机配置。

```powershell
Set-Location -LiteralPath 'C:\Projects\Zhisway'
if (-not (Test-Path -LiteralPath '.zhisway/config.yaml')) {
    Copy-Item -LiteralPath '.zhisway/config.yaml.example' -Destination '.zhisway/config.yaml'
}
```

### 3. 填写自己的 DeepSeek API Key

打开刚复制的配置文件。

```powershell
notepad '.zhisway/config.yaml'
```

首次使用 DeepSeek 时，把模板内容替换为下面的 YAML。将 `YOUR_DEEPSEEK_API_KEY` 换成你自己的 DeepSeek API Key，然后保存。[DeepSeek API 文档](https://api-docs.deepseek.com/)

```yaml
providers:
  - name: DeepSeek
    protocol: openai
    model: deepseek-flash
    base_url: https://api.deepseek.com
    api_key: "YOUR_DEEPSEEK_API_KEY"
```

真实密钥保存在本机的 `.zhisway/config.yaml`，该文件由 Git 忽略。添加模型时，在同一份 `providers` 列表追加一项。`protocol: openai` 对应 Chat Completions，可以用 `base_url` 指定兼容端点。`protocol: anthropic` 对应 Anthropic Messages。

### 4. 启动 Zhisway

保存配置后，在同一个项目目录运行下面的命令。首次运行时，uv 会按 `uv.lock` 安装依赖。

```powershell
uv run --locked zhisway
```

也可以运行 `uv run --locked python -m zhisway`。

## 对话

只有一个模型时直接进入对话。有多个模型时，用方向键选中一项，再按 `Enter` 确认。

- `Enter` 发送，`Shift+Enter` 换行。终端无法识别组合键时，可以用 `Ctrl+J` 换行。
- 正文边收到边显示，结束后完整排版一次，并显示总耗时。
- 本次会话的已完成问答随新请求发送。重启从空历史开始。
- 空闲时输入 `/exit`，或按 `Ctrl+C` 退出并返回终端。

生成中按 `Esc` 或 `Ctrl+C` 结束本轮，之后可以继续提问。`/plan` 切到只读计划模式，`/do` 回默认模式并继续执行。

## 工具权限

按 `Shift+Tab` 在四档权限模式间切换。默认模式中读取项目文件可以直接完成，文件修改和命令按匹配规则决定是否询问。

待批准时用方向键和回车选择，也可以按 `1` 允许本次、`2` 永久允许或 `3` 拒绝本次。永久规则保存到本地 `.zhisway/settings.local.yaml`。如需团队共享规则，可将权限模板复制为 `.zhisway/settings.yaml`。[权限模板](.zhisway/settings.yaml.example)

## 接入 MCP 工具

把 [MCP 配置模板](docs/superpowers/sprint-06-MCP/mcp-servers.example.yaml) 复制到项目根目录并命名为 `.zhisway.yaml`，再从项目根目录启动。对「调用 qinghe-local 服务获取代号」的请求，模型可调用 `mcp__qinghe-local__qinghe`，工具返回 `代号=青禾`。

多个项目共用的服务可放在 `~/.zhisway/config.yaml` 的 `mcp_servers` 中。项目配置中的同名服务整项覆盖用户配置。HTTP 服务用 Streamable HTTP 地址，环境变量和请求头中的 `${VAR}` 会在启动时展开。权限规则可使用 `mcp__qinghe-local__*` 匹配服务提供的工具。

## 上下文管理

长对话会在接近模型窗口时自动压缩。输入 `/compact` 可主动生成摘要，界面显示压缩前后的 Token 估算，按 `Esc` 可取消。每个模型可以配置 `context_window`，单位为 Token。缺省值为 Messages 200,000、Chat Completions 128,000。自动摘要在估算达到窗口减 33,000 时触发，窗口不大于 33,000 时只执行工具结果预算。

超大的工具结果保存在本地 `.zhisway/sessions/<运行ID>/tool-results/`，工具回执携带重读路径。退出后仍可在磁盘查看这些文件，聊天历史随进程结束清空。[上下文验收记录](docs/superpowers/sprint-07-上下文管理/验收记录.md)

## 查看模型调用日志

从启动 Zhisway 的目录查看 `.zhisway/logs/`。每次启动用一个 JSONL 文件，首次写入时创建。成功、失败或取消的模型调用各占一行，保存消息摘要和条数、计时、接口返回的 Token 用量及错误类别。日志目录由 Git 忽略。

用 PowerShell 查看最近一次运行的日志。

```powershell
$latestLog = Get-ChildItem -LiteralPath '.zhisway/logs' -Filter 'model-calls-*.jsonl' |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1
Get-Content -LiteralPath $latestLog.FullName -Encoding utf8
```

`first_text_ms` 是从准备请求到收到首段正文的时间，`latency_ms` 是整轮耗时。失败时看 `error_type` 和 `error_stage`。用量为 `null` 表示未取得对应计数。[DeepSeek 实测读法](docs/superpowers/sprint-01-终端流式对话/验收记录.md#模型调用日志验收)

各阶段的范围、实施进度和验收记录见[路线图](docs/roadmap.md)。
