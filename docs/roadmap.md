# Zhisway 路线图

Zhisway 先做终端编程助手，再进入桌面通用助手阶段。

| 阶段 | 交付目标 | 进度 |
| --- | --- | --- |
| 01 终端流式对话 | 同一份 YAML 配多个模型，启动时选定一个。通过 TUI 验收两种协议、流式显示、多轮历史、Markdown、计时、错误恢复和退出。每次模型调用写一行本地 JSONL。 | 基础对话与日志已验收 · [验收记录](superpowers/sprint-01-终端流式对话/验收记录.md) |
| 02 工具系统 | 注册和执行六项工具，Anthropic Messages 与 Chat Completions 各完成一次结果回灌，TUI 展示工具状态和结果。 | 六工具通过本地自动化，两套 DeepSeek 接口均实测读文件回灌 · [验收记录](superpowers/sprint-02-工具系统/验收记录.md) |
| 03 Agent 循环 | 多批工具调用、保序并发、用量、停止约束、计划模式和生成取消。 | 两协议读写闭环和自动化通过 · [验收记录](superpowers/sprint-03-Agent循环/验收记录.md) |
| 04 系统提示词 | 固定模块、环境段、计划提醒和两协议缓存用量。 | 自动化通过并实测两协议缓存读取 · [验收记录](superpowers/sprint-04-系统提示词/验收记录.md) |
| 05 权限系统 | 五层工具判定、本地精确规则、四档模式和终端审批。 | 已验收单文件修改及真实测试命令 · [验收记录](superpowers/sprint-05-权限系统/验收记录.md) |
| 06 MCP | 同时接入 stdio 与 Streamable HTTP，将远端工具注册到权限和 Agent 循环。 | 两种本机传输、退出和两套 DeepSeek 接口回灌通过 · [验收记录](superpowers/sprint-06-MCP/验收记录.md) |
| 07 上下文管理 | 大工具结果落盘，支持自动摘要、`/compact` 和超限后一次重试。 | 模拟超限恢复和两套 DeepSeek 手动压缩通过。摘要原文保护与原生终端闭环待补齐 · [验收记录](superpowers/sprint-07-上下文管理/验收记录.md) |
| 08 记忆系统 | 加入跨会话记忆。 | 待设计 |
| 09 内置命令 | 建立 Slash Command 注册、解析与执行流程。 | 待设计 |
| 10 技能系统 | 发现、加载并使用技能包。 | 待设计 |
| 11 生命周期钩子 | 在约定的生命周期事件运行钩子并处理结果。 | 待设计 |
| 12 子 Agent | 创建子 Agent，把独立任务的执行结果交还主 Agent。 | 待设计 |
| 13 Worktree | 用 Git 工作树隔离并行开发的变更。 | 待设计 |
| 14 Agent Teams | 组织长期协作的成员、任务及消息。 | 待设计 |

第一阶段的基础对话通过两套 SDK 的联调和 DeepSeek 的真实对话验收。Windows Terminal 的组合键、退出清理、缩放、滚轮和退出后的原生回滚由用户完成实机复验。

模型调用日志通过两种协议的模拟测试，以及 DeepSeek Chat Completions 的两轮成功和一次失败实测。第二阶段工具联调已取得 DeepSeek Anthropic Messages 兼容端点的真实用量。Windows Terminal 图形窗口的工具回滚待复验。桌面版的范围和界面另行设计。[日志验收](superpowers/sprint-01-终端流式对话/验收记录.md#模型调用日志验收)
