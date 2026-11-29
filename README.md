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

各阶段的范围、实施进度和验收记录见[路线图](docs/roadmap.md)。
