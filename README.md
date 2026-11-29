# Zhisway

Zhisway 是一个 Python 终端编程助手。第一阶段用 Textual 提供启动选模、多轮流式对话、回应计时和 Markdown 显示。

## 配置与启动

需要 Python 3.12+ 和 uv。从项目根目录执行以下命令安装依赖并准备本机配置。

```powershell
uv sync
if (-not (Test-Path -LiteralPath '.zhisway/config.yaml')) {
    Copy-Item -LiteralPath '.zhisway/config.yaml.example' -Destination '.zhisway/config.yaml'
}
```

编辑本机的 `.zhisway/config.yaml`，把 `providers` 中的模型和 API 密钥换成自己的。`protocol: anthropic` 走 Anthropic Messages。`protocol: openai` 走 Chat Completions，可以加 `base_url` 指定兼容端点。添加模型时，在同一份 `providers` 列表追加一项即可。真实配置由 Git 忽略。

从项目根目录运行任一入口。

```powershell
uv run --locked zhisway
uv run --locked python -m zhisway
```

## 对话

只有一个模型时直接进入对话。有多个模型时，用方向键选中一项，再按 `Enter` 确认。

- `Enter` 提交，`Alt+Enter` 或 `Ctrl+J` 换行。
- 正文边收到边显示，结束后完整排版一次，并显示总耗时。
- 本次会话的已完成问答随新请求发送。重启从空历史开始。
- 空闲时输入 `/exit`，或按 `Ctrl+C` 退出并返回终端。

各阶段的范围、实施进度和验收记录见[路线图](docs/roadmap.md)。
