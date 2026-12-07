# Zhisway 路线图

Zhisway 提供终端版和 Windows 桌面版，两端复用同一 Python 核心。[终端安装与启动](../README.md#配置与启动)

## 功能与验收进度

当前源码按目录分工。桌面界面和 Electron 宿主位于 [frontend/](../frontend/)，本机服务入口和两端共用的 Python 包位于 [backend/](../backend/)。Python 源码入口为 [backend/src/zhisway/](../backend/src/zhisway/)。

复验旧提交时使用该提交中的目录和命令。早期阶段的历史快照及验收记录中，Python 包的原始路径为 `src/zhisway/`。

实施计划给出任务顺序与预期结果。实际交付进度及仍待验证的场景见下表和各阶段验收记录。复跑自动化测试前，在仓库根目录运行 `uv sync --locked` 安装依赖。

| 阶段 | 交付目标 | 技术文档 | 实际进度 |
| --- | --- | --- | --- |
| 01 终端流式对话 | 同一份 YAML 配多个模型，启动时选定一个。通过 TUI 验收两种协议、流式显示、多轮历史、Markdown、计时、错误恢复和退出。每次模型调用写一行本地 JSONL。 | [设计](superpowers/sprint-01-终端流式对话/设计.md) · [实施计划](superpowers/sprint-01-终端流式对话/实施计划.md) | 基础对话与日志已验收。换行提交、无效 YAML 和地址的启动提示已通过离线测试 · [验收记录](superpowers/sprint-01-终端流式对话/验收记录.md) |
| 02 工具系统 | 执行六项内置工具，支持按行分段读取、文件版本检查和编辑预览。两种模型协议接收工具回执。 | [设计](superpowers/sprint-02-工具系统/设计.md) · [实施计划](superpowers/sprint-02-工具系统/实施计划.md) | 分段读取、外部修改拦截、变更预览和数值异常参数已通过离线回归。两套 DeepSeek 已实测读文件回灌 · [验收记录](superpowers/sprint-02-工具系统/验收记录.md) |
| 03 Agent 循环 | 多批工具调用、保序并发、用量、停止约束、计划模式和生成取消。 | [设计](superpowers/sprint-03-Agent循环/设计.md) · [实施计划](superpowers/sprint-03-Agent循环/实施计划.md) | 两协议读写闭环、取消回执和参数转换失败后的同批续答已离线复验。原生窗口及对应的真实端点场景待验 · [验收记录](superpowers/sprint-03-Agent循环/验收记录.md) |
| 04 系统提示词 | 固定行为指令、架构与命令环境、计划提醒和两协议缓存用量。 | [设计](superpowers/sprint-04-系统提示词/设计.md) · [实施计划](superpowers/sprint-04-系统提示词/实施计划.md) | 固定指令、Shell 采集、两协议前缀及计划提醒与只读 MCP 的组合已通过离线测试。环境变化后的实际缓存命中待验 · [验收记录](superpowers/sprint-04-系统提示词/验收记录.md) |
| 05 权限系统 | 五层工具判定、允许与拒绝及询问规则、四档模式和终端审批。 | [设计](superpowers/sprint-05-权限系统/设计.md) · [实施计划](superpowers/sprint-05-权限系统/实施计划.md) | 已验收显式询问、读写审批的规范目标、本地授权持久化和实际测试命令 · [验收记录](superpowers/sprint-05-权限系统/验收记录.md) |
| 06 MCP | 接入 stdio 与 Streamable HTTP，按需加载工具定义，并提供会话断开恢复、权限裁决和结果回灌。 | [设计](superpowers/sprint-06-MCP/设计.md) · [实施计划](superpowers/sprint-06-MCP/实施计划.md) | 两协议的工具检索、定义加载和本机回灌已通过模拟模型验收。会话恢复和含已知配置凭据的工具定义隔离已离线验证。真实 Token 与第三方服务待验 · [验收记录](superpowers/sprint-06-MCP/验收记录.md) |
| 07 上下文管理 | 大工具结果落盘，支持自动摘要、`/compact`、按整份输入估算窗口与恢复文件片段，以及超限后一次重试。 | [设计](superpowers/sprint-07-上下文管理/设计.md) · [实施计划](superpowers/sprint-07-上下文管理/实施计划.md) | 两套 DeepSeek 均实测两次压缩后保留早期原话。离线验收在 50,000 Token 窗口带长工具定义连续读完 12 份文件。真实超限与原生终端闭环待验 · [验收记录](superpowers/sprint-07-上下文管理/验收记录.md) |
| 08 记忆系统 | 加载项目指令，支持会话存档与恢复、自动笔记和主动召回。 | [设计](superpowers/sprint-08-记忆系统/设计.md) · [实施计划](superpowers/sprint-08-记忆系统/实施计划.md) | 会话恢复与正文主动召回已用两种 DeepSeek 协议验收。Windows ConPTY 两入口覆盖 12 个场景，含本机模拟的五轮提取、忙时切换和长档压缩。图形窗口操作待验 · [验收记录](superpowers/sprint-08-记忆系统/验收记录.md) |
| 09 内置命令 | 统一命令注册、帮助、补全和分发，支持会话与笔记管理，按检查点恢复文件、对话或两者。 | [设计](superpowers/sprint-09-内置命令/设计.md) · [实施计划](superpowers/sprint-09-内置命令/实施计划.md) | 两个终端入口已验收三种回退与重启恢复。两套 DeepSeek 协议完成真实审查回合，图形窗口操作待验 · [验收记录](superpowers/sprint-09-内置命令/验收记录.md) |
| 10 技能系统 | 三层技能目录、授权安装、两阶段激活、三档隔离背景和 Markdown、MCP 命令。 | [设计](superpowers/sprint-10-技能系统/设计.md) · [实施计划](superpowers/sprint-10-技能系统/实施计划.md) | 两个终端入口通过 ConPTY 验收。两种 DeepSeek 协议均实测自然语言激活和 `full` 隔离。公开 GitHub 和单文件安装已验证，Skills.sh 完整公网安装及图形窗口交互待复验 · [验收记录](superpowers/sprint-10-技能系统/验收记录.md) |
| 11 生命周期钩子 | 11 个生命周期事件、前置拦截、请求提醒、项目 Shell 与 HTTP 授权。 | [设计](superpowers/sprint-11-生命周期钩子/设计.md) · [实施计划](superpowers/sprint-11-生命周期钩子/实施计划.md) | 17 项验收覆盖权限、事件和 Windows ConPTY 两入口。两种 DeepSeek 协议均实测首轮提醒及同 ID 拒绝回执。图形窗口交互待验，子 Agent 实际调度由 Sprint 12 接续 · [验收记录](superpowers/sprint-11-生命周期钩子/验收记录.md) |
| 12 子 Agent | 支持定义式和 Fork 任务、前后台移交、审批、取消、续派及完成提醒。 | [设计](superpowers/sprint-12-子Agent/设计.md) · [实施计划](superpowers/sprint-12-子Agent/实施计划.md) | 阶段已验收。Windows ConPTY 两入口验证 Esc 移交与 Ctrl+C 取消，两种 DeepSeek 协议实测同 ID 回执。真实缓存命中及图形终端交互待验证 · [验收记录](superpowers/sprint-12-子Agent/验收记录.md) |
| 13 Worktree | 管理 Git 工作树、恢复会话的操作目录并隔离前后台子 Agent 的变更。 | [设计](superpowers/sprint-13-工作树隔离/设计.md) · [实施计划](superpowers/sprint-13-工作树隔离/实施计划.md) | 22 项验收覆盖创建、移交、续派、变更保护与清理。主目录 638 项回归通过，两个 Windows ConPTY 入口已实测，真实端点及图形终端待验 · [验收记录](superpowers/sprint-13-工作树隔离/验收记录.md) |
| 14 Agent Teams | 在进程内协作，支持队员续写、共享任务、同队邮箱、Lead 唤醒、Plan 审批和工作树收敛。 | [设计](superpowers/sprint-14-团队协作/设计.md) · [实施计划](superpowers/sprint-14-团队协作/实施计划.md) | 进程内主线已验收。主目录 654 项回归通过，两个 Windows ConPTY 入口覆盖续写、审批、集成与清理。分窗实机与真实模型端点待验 · [验收记录](superpowers/sprint-14-团队协作/验收记录.md) |
| 15 桌面版基础 | Windows Electron 源码入口，原生工作区选择、流式对话、审阅审批、停止和 JSONL 恢复。桌面设置支持自定义模型供应商和默认模型。 | [设计](superpowers/sprint-15-桌面版基础/设计.md) · [实施计划](superpowers/sprint-15-桌面版基础/实施计划.md) | 18 项逐项记录。真实 Electron 配本机模拟端点完成核心闭环，OpenAI 与 Anthropic 兼容端点均实测读改和重启续写。两个终端入口通过 ConPTY，部分人工交互待复验。旧版字号对照通过 Windows Electron 检查。桌面供应商的加密保存、重启恢复、模型路由与推理等级已通过 Electron 和本机模拟端点验收，新设置入口的真实端点待复验 · [验收记录](superpowers/sprint-15-桌面版基础/验收记录.md) |
| 16 桌面审批与变更 | 输入框上方审批、工具执行回执与右侧本轮实际变更。 | [设计](superpowers/sprint-16-桌面审批与变更/设计.md) · [实施计划](superpowers/sprint-16-桌面审批与变更/实施计划.md) · [验收记录](superpowers/sprint-16-桌面审批与变更/验收记录.md) | 真实 Electron 与本机模拟模型核对 18 项。两行审批卡、长差异与实际写入已用三文件混合裁决复验。紧凑目录和三条面板分隔线已用 16 文件实机核对，覆盖滚动、差异切换与窄窗拖动。聊天内容区可独立伸缩。输入区悬浮和细滚动条已用长对话实机复验。侧栏摘要、工作区操作、放大镜搜索和会话菜单右侧展开已通过 Electron 回归。Plan 与权限模式归入下一阶段。 |
| 17 桌面权限模式 | 输入框权限菜单切换四档，每轮使用发送时所选的模式。 | [设计](superpowers/sprint-17-桌面权限模式/设计.md) · [实施计划](superpowers/sprint-17-桌面权限模式/实施计划.md) · [验收记录](superpowers/sprint-17-桌面权限模式/验收记录.md) | Windows Electron 与本机模拟模型通过四档审批、写入、只读工具和命令执行回归。桌面 API 验证旧请求、非法模式和重试。真实模型端点待复验。 |
| 18 右侧工作区标签 | 可打开文件、变更和侧边聊天标签，可收起右栏并保留标签内容。 | [设计](superpowers/sprint-18-右侧工作区标签/设计.md) · [实施计划](superpowers/sprint-18-右侧工作区标签/实施计划.md) · [验收记录](superpowers/sprint-18-右侧工作区标签/验收记录.md) | 目录浏览、键盘切换和窄窗回退通过 Electron 验证。侧边聊天入口与关闭确认见 [Sprint 21 验收记录](superpowers/sprint-21-桌面子智能体/验收记录.md)。 |
| 19 桌面连接器 | 在设置中切换内置工具、登记和授权工作区 MCP、查看和导入 Skill。 | [设计](superpowers/sprint-19-桌面连接器/设计.md) · [实施计划](superpowers/sprint-19-桌面连接器/实施计划.md) | Electron 验证三页交互及导入。本机 stdio 服务与模拟模型完成真实工具调用，Skill 激活和文件审批回归通过。第三方 MCP 与真实模型联调待验 · [验收记录](superpowers/sprint-19-桌面连接器/验收记录.md) |
| 20 桌面文件回退 | 在右侧「变更」选择会话检查点，预览并确认受管文件回退，保留对话。 | [设计](superpowers/sprint-20-桌面文件回退/设计.md) · [实施计划](superpowers/sprint-20-桌面文件回退/实施计划.md) · [验收记录](superpowers/sprint-20-桌面文件回退/验收记录.md) | Windows Electron 与本机模拟模型通过取消、重启后回退以及对话保留。Python 51 项定向回归通过。真实模型端点未复跑。 |
| 21 桌面子智能体 | 具名前台派发可带入主对话快照。右侧栏可直接创建持久化侧边聊天，与主对话独立保存历史并并行回复。 | [设计](superpowers/sprint-21-桌面子智能体/设计.md) · [实施计划](superpowers/sprint-21-桌面子智能体/实施计划.md) | Windows Electron 和本机模拟模型验证空会话直聊、子智能体 Fork、重启续聊、并行回复和分支删除。真实供应商端点待实测 · [验收记录](superpowers/sprint-21-桌面子智能体/验收记录.md) |
| 22 桌面团队协作 | 左栏支持建队、工作树队员、任务板、邮箱、Plan 与工具审批、暂停和恢复。 | [设计](superpowers/sprint-22-桌面团队协作/设计.md) · [实施计划](superpowers/sprint-22-桌面团队协作/实施计划.md) | 使用 Electron、本机模拟模型与临时 Git 仓库验证建队、派员、报告和任务板。API 覆盖跨端点审批与未提交改动保护 · [验收记录](superpowers/sprint-22-桌面团队协作/验收记录.md) |
| 23 桌面推理展示 | 复用旧版折叠区块，显示实际处理状态。官方 DeepSeek 与小米 MiMo 返回可展示推理文本时可展开。 | [设计](superpowers/sprint-23-桌面推理展示/设计.md) · [实施计划](superpowers/sprint-23-桌面推理展示/实施计划.md) | Windows Electron 与本机模拟接口验证显示和会话切换，Python 覆盖端点、脱敏与截断。真实供应商端点待复验 · [验收记录](superpowers/sprint-23-桌面推理展示/验收记录.md) |
| 24 桌面处理过程 | 显示整轮计时、工具回执和会话统计。「设置 → 运行日志」按 `run_id` 展开模型请求、工具、审批和续答，查看每步耗时与错误，可在重启后按会话或工作区查询。 | [设计](superpowers/sprint-24-桌面处理过程/设计.md) · [实施计划](superpowers/sprint-24-桌面处理过程/实施计划.md) | Windows Electron 与本机模拟模型验证计时、统计、工具失败、续答和重启后回合查询。Python 覆盖持久化、并发隔离、协议失败及重新压缩后续答。真实模型端点的统计和界面待复验 · [验收记录](superpowers/sprint-24-桌面处理过程/验收记录.md) |
| 25 桌面对话委派 | 对话直接派子智能体或组队、分工和记录共享任务，队员回报后 Lead 可以自动续写。 | [设计](superpowers/sprint-25-桌面对话委派/设计.md) · [实施计划](superpowers/sprint-25-桌面对话委派/实施计划.md) | Windows Electron 与本机模拟模型验证一条消息组队、两名队员读取、Lead 自动汇总。桌面 API 覆盖文件审批、草稿暂缓所用的只读探测、Plan 限制、回报去重和失败重试。真实供应商端点待验 · [验收记录](superpowers/sprint-25-桌面对话委派/验收记录.md) |
| 26 桌面对话排版 | 按顺序折叠推理和工具步骤，使用独立的 Markdown 组件排版正文。 | [设计](superpowers/sprint-26-桌面对话排版/设计.md) · [实施计划](superpowers/sprint-26-桌面对话排版/实施计划.md) | Windows Electron 用本机模拟模型验证步骤顺序、审批、整轮计时、会话切换及 650 像素窄窗滚动。复查覆盖空白回复、多工具取消和引用式链接，35 项前端非图形测试及 15 项桌面 API 定向测试通过 · [验收记录](superpowers/sprint-26-桌面对话排版/验收记录.md) |
| 27 桌面技能补全 | 输入 `/` 查看当前工作区的技能，选择、补充参数并发送。 | [设计](superpowers/sprint-27-桌面技能补全/设计.md) · [实施计划](superpowers/sprint-27-桌面技能补全/实施计划.md) | Windows Electron 用本机模拟模型验证筛选、键鼠、工作区切换及实际技能入参。后端回归覆盖 Plan、隔离技能和审批 · [验收记录](superpowers/sprint-27-桌面技能补全/验收记录.md) |
| 28 桌面手动压缩 | 在 `/` 菜单中或直接执行 `/compact`，显示估算 Token、支持停止和摘要恢复。 | [设计](superpowers/sprint-28-桌面手动压缩/设计.md) · [实施计划](superpowers/sprint-28-桌面手动压缩/实施计划.md) | Electron 用本机模拟模型验证菜单、停止、别名重试、Token 结果及摘要续聊。60 项 Python 定向回归、43 项前端非图形测试通过 · [验收记录](superpowers/sprint-28-桌面手动压缩/验收记录.md) |
| 29 桌面内置命令 | 在命令菜单执行 `/clear`、`/status` 和 `/resume`，新建、查看及恢复会话。 | [设计](superpowers/sprint-29-桌面内置命令/设计.md) · [实施计划](superpowers/sprint-29-桌面内置命令/实施计划.md) | Electron 使用本机模拟模型验证旧存档保留、状态数据、按标题恢复和工作区隔离。45 项前端非图形和 11 项后端定向测试通过 · [验收记录](superpowers/sprint-29-桌面内置命令/验收记录.md) |

第一阶段的基础对话通过两套 SDK 的联调和 DeepSeek 的真实对话验收。Windows Terminal 的组合键、退出清理、缩放、滚轮和退出后的原生回滚由用户完成实机复验。

模型调用日志通过两种协议的模拟测试，以及 DeepSeek Chat Completions 的两轮成功和一次失败实测。第二阶段工具联调已取得 DeepSeek Anthropic Messages 兼容端点的真实用量。Windows Terminal 图形窗口的工具回滚待复验。[日志验收](superpowers/sprint-01-终端流式对话/验收记录.md#模型调用日志验收)

## 2026-12-07 集成复验

Windows 下使用独立的临时用户目录复验，Python 全量测试通过 857 项，前端与 Electron 测试通过 72 项。前端生产构建和 Python 源码包、Wheel 构建均通过。桌面会话的流式回复、审批、停止和重启续聊经实际 Electron 与本机模拟模型验证。

真实模型端点和第三方 MCP 联调的进度参见各阶段验收记录。[工作区数据存储方案](superpowers/specs/2026-12-04-workspace-storage-design.md)仍待集成到主分支。
