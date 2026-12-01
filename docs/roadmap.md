# Zhisway 路线图

Zhisway 当前聚焦终端编程助手，后续将扩展为桌面通用助手。[安装与启动](../README.md#配置与启动)

## 功能与验收进度

验收记录列出已观察到的行为和仍待验证的场景。复跑自动化测试前，在仓库根目录运行 `uv sync --locked` 安装依赖。

| 阶段 | 交付目标 | 技术文档 | 实际进度 |
| --- | --- | --- | --- |
| 01 终端流式对话 | 同一份 YAML 配多个模型，启动时选定一个。通过 TUI 验收两种协议、流式显示、多轮历史、Markdown、计时、错误恢复和退出。每次模型调用写一行本地 JSONL。 | [设计](superpowers/sprint-01-终端流式对话/设计.md) · [实施计划](superpowers/sprint-01-终端流式对话/实施计划.md) | 基础对话与日志已验收，换行提交回归已复验 · [验收记录](superpowers/sprint-01-终端流式对话/验收记录.md) |
| 02 工具系统 | 执行六项内置工具，支持按行分段读取、文件版本检查和编辑预览。两种模型协议接收工具回执。 | [设计](superpowers/sprint-02-工具系统/设计.md) · [实施计划](superpowers/sprint-02-工具系统/实施计划.md) | 分段读取、外部修改拦截、变更预览和终端审批已通过离线回归。两套 DeepSeek 已实测读文件回灌 · [验收记录](superpowers/sprint-02-工具系统/验收记录.md) |
| 03 Agent 循环 | 多批工具调用、保序并发、用量、停止约束、计划模式和生成取消。 | [设计](superpowers/sprint-03-Agent循环/设计.md) · [实施计划](superpowers/sprint-03-Agent循环/实施计划.md) | 两协议读写闭环及取消回执通过。状态栏与 JSONL 的取消用量差异已离线复验，原生窗口及相同时序的真实端点待验 · [验收记录](superpowers/sprint-03-Agent循环/验收记录.md) |
| 04 系统提示词 | 固定行为指令、架构与命令环境、计划提醒和两协议缓存用量。 | [设计](superpowers/sprint-04-系统提示词/设计.md) · [实施计划](superpowers/sprint-04-系统提示词/实施计划.md) | 固定指令、Shell 采集和两协议前缀已通过离线测试。环境变化后的实际缓存命中待验 · [验收记录](superpowers/sprint-04-系统提示词/验收记录.md) |
| 05 权限系统 | 五层工具判定、允许与拒绝及询问规则、四档模式和终端审批。 | [设计](superpowers/sprint-05-权限系统/设计.md) · [实施计划](superpowers/sprint-05-权限系统/实施计划.md) | 已验收审批、显式询问、本地授权持久化和实际测试命令 · [验收记录](superpowers/sprint-05-权限系统/验收记录.md) |
| 06 MCP | 接入 stdio 与 Streamable HTTP，按需加载工具定义，并提供会话断开恢复、权限裁决和结果回灌。 | [设计](superpowers/sprint-06-MCP/设计.md) · [实施计划](superpowers/sprint-06-MCP/实施计划.md) | 两协议的工具检索、定义加载和本机回灌已通过模拟模型验收。会话断开恢复通过 SDK 离线测试，真实 Token 与第三方服务待验 · [验收记录](superpowers/sprint-06-MCP/验收记录.md) |
| 07 上下文管理 | 大工具结果落盘，支持自动摘要、`/compact`、按窗口预算恢复文件片段和超限后一次重试。 | [设计](superpowers/sprint-07-上下文管理/设计.md) · [实施计划](superpowers/sprint-07-上下文管理/实施计划.md) | 两套 DeepSeek 均实测两次压缩后保留早期原话。离线验收在 50,000 Token 窗口连续读取 12 份文件并完成会话。真实超限与原生终端闭环待验 · [验收记录](superpowers/sprint-07-上下文管理/验收记录.md) |
| 08 记忆系统 | 加入跨会话记忆。 | — | 待设计 |
| 09 内置命令 | 建立 Slash Command 注册、解析与执行流程。 | — | 待设计 |
| 10 技能系统 | 发现、加载并使用技能包。 | — | 待设计 |
| 11 生命周期钩子 | 在约定的生命周期事件运行钩子并处理结果。 | — | 待设计 |
| 12 子 Agent | 创建子 Agent，把独立任务的执行结果交还主 Agent。 | — | 待设计 |
| 13 Worktree | 用 Git 工作树隔离并行开发的变更。 | — | 待设计 |
| 14 Agent Teams | 组织长期协作的成员、任务及消息。 | — | 待设计 |

第一阶段的基础对话通过两套 SDK 的联调和 DeepSeek 的真实对话验收。Windows Terminal 的组合键、退出清理、缩放、滚轮和退出后的原生回滚由用户完成实机复验。

模型调用日志通过两种协议的模拟测试，以及 DeepSeek Chat Completions 的两轮成功和一次失败实测。第二阶段工具联调已取得 DeepSeek Anthropic Messages 兼容端点的真实用量。Windows Terminal 图形窗口的工具回滚待复验。桌面版的范围和界面另行设计。[日志验收](superpowers/sprint-01-终端流式对话/验收记录.md#模型调用日志验收)
