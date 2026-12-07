# Zhisway

Zhisway 是一个 Python 编程助手，可在 Windows 桌面窗口或终端中使用。它可以流式对话、查找和修改项目文件、运行测试、连接 MCP 服务，在长对话中自动压缩上下文，并能在重启后续聊或从笔记召回项目约定。

[配置与启动](#配置与启动) · [对话与命令](#对话与命令) · [内置工具](#内置工具) · [工具权限](#工具权限) · [MCP](#接入-mcp-工具) · [上下文管理](#上下文管理) · [会话与记忆](#会话与记忆) · [模型日志](#查看模型调用日志)

## Windows 桌面版

在源码根目录运行以下命令。窗口打开后点工作区栏的“＋”选择任意已有目录。首次使用时，点击输入框右下角的「配置模型」，添加供应商和模型并设为默认，之后各工作区都可使用该模型。工作区也可通过可选的 `.zhisway/config.yaml` 提供专用模型。会话写入同一工作区的 `.zhisway/sessions/`。文件改动可以在右侧审阅后批准或拒绝。

```powershell
uv sync --locked --extra desktop
npm --prefix frontend ci
npm --prefix frontend run desktop:dev
```

[桌面版设计](docs/superpowers/sprint-15-桌面版基础/设计.md) · [验收记录](docs/superpowers/sprint-15-桌面版基础/验收记录.md)

输入框左下角的权限菜单可以切换默认权限、接受编辑、计划模式和跳过常规确认。选中的模式用于下一轮。同一个窗口内，各工作区保留各自的选择。刷新或重新启动后回到默认权限。[桌面权限模式](docs/superpowers/sprint-17-桌面权限模式/设计.md)

点击顶部的右侧栏按钮，再用标签条上的「＋」打开更多标签。「文件」浏览当前工作区目录，「变更」查看会话的实际文件改动。[右侧工作区标签](docs/superpowers/sprint-18-右侧工作区标签/设计.md)

打开「设置 → 连接器」可以切换本地工具、为工作区登记并启用 MCP 服务，以及查看或导入 Skill。工具和 MCP 的开关在下一轮发送消息时生效。导入 `SKILL.md` 或 ZIP 时可先检查文件，再安装到用户技能目录。[桌面连接器](docs/superpowers/sprint-19-桌面连接器/设计.md)

在桌面对话输入框开头输入 `/`，可以选择当前工作区的技能。用方向键移动，按 Enter、Tab 或点击填入命令。补上参数后发送，例如 `/review 重点检查测试覆盖`。[桌面技能补全](docs/superpowers/sprint-27-桌面技能补全/设计.md)

在菜单里选择 `/compact` 再发送，也可以直接输入 `/compact` 或 `/c` 手动压缩当前会话。完成后会显示压缩前后的估算 Token，摘要和近期对话会用于接下来的提问。[桌面手动压缩](docs/superpowers/sprint-28-桌面手动压缩/设计.md)

发送 `/clear` 可在当前工作区新建会话，`/status` 或 `/s` 查看会话状态，`/resume` 按标题查找并打开当前工作区的历史会话。这些命令也可从「内置命令」分组选择。[桌面内置命令](docs/superpowers/sprint-29-桌面内置命令/设计.md)

在聊天中输入「请派一个子智能体检查测试覆盖，完成后汇总」，模型可以直接分派。输入框上方处理子任务审批，点击「停止本轮」可以取消。左栏「子智能体」可查看最近任务，也可以手动指定角色和任务。

子智能体派发框的「Fork 当前对话」可将主对话快照带入本次任务。要持续追问，可直接从右侧新标签页打开「侧边聊天」并发送消息。主对话和侧边聊天可以同时回复，各自保存上下文。收起右侧栏会保留分支，点侧边聊天标签的 × 会先提示确认删除。[桌面子智能体与侧边聊天](docs/superpowers/sprint-21-桌面子智能体/设计.md)

在 Git 工作区，可以直接在聊天中要求组队并分工。队员在各自的工作树运行，回报后，空闲的 Lead 会话可以自动接着处理。左栏「团队协作」查看任务板、队员和邮箱，也可以处理 Plan、工具审批或手动派员。工作区需要将 `.zhisway/teams/` 和 `.zhisway/worktrees/` 加入 Git 忽略规则。[桌面对话委派](docs/superpowers/sprint-25-桌面对话委派/设计.md)

## 配置与启动

先克隆仓库，或下载仓库 ZIP 并解压。以下步骤以 Windows PowerShell 和 DeepSeek 为例。

### 1. 安装 uv

如果电脑上有 WinGet，可以用下面的命令安装 uv。其他安装方式见 [uv 官方安装说明](https://docs.astral.sh/uv/getting-started/installation/)。

```powershell
winget install --id=astral-sh.uv -e
```

安装后重新打开 PowerShell，运行 `uv --version` 确认 uv 可用。项目需要 Python 3.12 或更新版本。如果需要安装 Python，可运行 `uv python install 3.12`。

### 2. 复制配置模板

在资源管理器里打开你刚克隆或解压的 **Zhisway 文件夹**。确认这一层能同时看到 `README.md`、`pyproject.toml` 和 `uv.lock`。按 `Alt+D` 选中地址栏，再按 `Ctrl+C` 复制文件夹的完整路径。

把下面的命令复制到 PowerShell 运行。看到路径提示时，粘贴刚复制的地址并按回车。

```powershell
$zhiswaySource = Read-Host '粘贴 Zhisway 源码文件夹的完整路径'
Set-Location -LiteralPath $zhiswaySource -ErrorAction Stop
if (-not (Test-Path -LiteralPath '.zhisway/config.yaml.example' -PathType Leaf)) {
    throw '找不到 Zhisway 的配置模板，请检查粘贴的是源码文件夹的路径。'
}

if (-not (Test-Path -LiteralPath '.zhisway/config.yaml')) {
    Copy-Item -LiteralPath '.zhisway/config.yaml.example' -Destination '.zhisway/config.yaml' -ErrorAction Stop
}
```

PowerShell 会停在 Zhisway 源码目录。已有的 `.zhisway/config.yaml` 会保留，继续在同一个窗口完成下一步。

#### 已手动复制配置

如果你已在资源管理器把文件放到 Zhisway 源码目录下的 `.zhisway/config.yaml`，可以跳过上面的复制命令。PowerShell 还没进入源码目录时，运行下面两行，在提示处粘贴能看到 `pyproject.toml` 和 `uv.lock` 的那层文件夹路径。

```powershell
$zhiswaySource = Read-Host '粘贴 Zhisway 源码文件夹的完整路径'
Set-Location -LiteralPath $zhiswaySource -ErrorAction Stop
```

- 刚复制的是模板，运行 `notepad '.zhisway/config.yaml'`，按[第 3 步](#3-填写自己的-deepseek-api-key)填好模型和密钥。
- 已经填好模型和密钥，直接运行 `uv run --locked zhisway`。[启动选项](#4-启动-zhisway)

### 3. 填写自己的 DeepSeek API Key

在同一个 PowerShell 窗口打开本机模型配置。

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

真实密钥保存在本机的 `.zhisway/config.yaml`，该文件由 Git 忽略。

#### 配置多个模型

在同一份 `.zhisway/config.yaml` 中保留一个 `providers:`，在下面追加模型条目。每个 `- name:` 对齐，表示一个可选配置。下面的例子在已有 DeepSeek 条目后加入一个 Anthropic 模型。实际操作时保留已经配好的 DeepSeek，从第二个 `- name:` 开始追加，并把新条目的模型占位值和 API Key 换成你自己的。

```yaml
providers:
  - name: "DeepSeek · Chat Completions"
    protocol: openai
    model: deepseek-flash
    base_url: https://api.deepseek.com
    api_key: "YOUR_DEEPSEEK_API_KEY"
  - name: "Claude · Anthropic Messages"
    protocol: anthropic
    model: "YOUR_ANTHROPIC_MODEL"
    api_key: "YOUR_ANTHROPIC_API_KEY"
```

| 字段 | 怎么填 |
| --- | --- |
| `name` | 自己起的显示名，必须是含有非空白字符的字符串。可以用中文和空格，也允许重名。给不同条目取容易区分的名字，选模时更好认。全数字名称请加引号，例如 `name: "2026"`。 |
| `protocol` | 按端点支持的接口填，固定用小写 `openai`（Chat Completions）或 `anthropic`（Anthropic Messages）。 |
| `model` | 填供应商实际接受的模型 ID，例如 `deepseek-flash`。选模界面会同时显示 `name` 和 `model`。 |
| `api_key` | 填这条配置使用的端点所需的密钥。 |
| `base_url` | 兼容端点填包含主机的 HTTP 或 HTTPS 绝对地址，可以带端口和代理路径。查询部分和 `?` 分隔符均省略。省略字段或留空时使用该协议的官方默认地址。 |

同一个协议可以配置多条，例如给两个 Chat Completions 模型都填 `protocol: openai`，分别填写各自的 `name`、`model` 和连接信息。

保存后重新启动。多个条目按 YAML 中的顺序显示，按方向键选择并用 `Enter` 确认。只有一条配置时直接进入对话。[配置字段和启动选模](docs/superpowers/sprint-01-终端流式对话/设计.md#启动与配置)

Anthropic 条目的 `thinking` 可为无工具且没有工具调用历史的请求启用扩展思考。普通编程对话携带工具定义，这类请求会关闭扩展思考。各模型的 `context_window` 用法见[上下文管理](#上下文管理)。[工具回合的协议行为](docs/superpowers/sprint-02-工具系统/设计.md#从第一次请求到续答)

### 4. 启动 Zhisway

保存配置后，在同一个项目目录运行下面的命令。首次运行时，uv 会按 `uv.lock` 安装依赖。

```powershell
uv run --locked zhisway
```

模块入口 `uv run --locked python -m zhisway` 也可以启动。用 `uv run --locked zhisway --version` 查看版本，这个命令无需填写模型配置。如果启动时报配置文件缺失，检查当前目录下的 `.zhisway/config.yaml`。YAML 或字段出错时，终端会显示对应位置。[启动和错误提示验收](docs/superpowers/sprint-01-终端流式对话/验收记录.md#基础对话验收)

### 在另一个项目里使用

如果你已经用 DeepSeek 跑通过，可以整份复制现有配置，直接复用模型和 API Key。

1. **Zhisway 源码目录**是你克隆或解压 Zhisway 的文件夹，和上文启动时用的是同一处。里面有 `README.md`、`pyproject.toml` 和 `uv.lock`。先在这个目录打开 PowerShell，下面的命令会自动记下它的路径。
2. **目标项目目录**是你想让 Zhisway 读文件、改代码或跑测试的那个项目。在资源管理器打开该文件夹，按 `Alt+D` 选中地址栏，再按 `Ctrl+C` 复制完整路径。目标项目用 Git 时，先在它自己的 `.gitignore` 中逐行加入 `/.zhisway/config.yaml`、`/.zhisway/logs/`、`/.zhisway/sessions/`、`/.zhisway/memory/` 和 `/ZHISWAY.local.md`，让密钥、日志、对话、项目笔记和本机指令留在本机。

在 Zhisway 源码目录运行下面这段。提示出现时粘贴目标项目路径并按回车。脚本会把源码目录下的 `.zhisway/config.yaml` 复制到目标项目的相同位置。目标项目已有这份文件时，直接用现有配置启动。

```powershell
$zhiswaySource = (Get-Location).Path
$sourceConfig = Join-Path $zhiswaySource '.zhisway/config.yaml'
$targetProject = Read-Host '粘贴你想让 Zhisway 操作的项目文件夹路径'
Set-Location -LiteralPath $targetProject -ErrorAction Stop

if (-not (Test-Path -LiteralPath '.zhisway/config.yaml')) {
    if (-not (Test-Path -LiteralPath $sourceConfig -PathType Leaf)) {
        throw '找不到 Zhisway 源码目录下的 .zhisway/config.yaml，请先完成模型配置。'
    }
    New-Item -Path '.zhisway' -ItemType Directory -Force -ErrorAction Stop | Out-Null
    Copy-Item -LiteralPath $sourceConfig -Destination '.zhisway/config.yaml' -ErrorAction Stop
}

uv run --project $zhiswaySource --locked zhisway
```

`config.yaml` 在各项目中是独立副本。以后更换模型或 API Key 时，更新你正在使用的项目里的那份配置。

`--project` 告诉 uv 从哪里找到 Zhisway 程序。`Set-Location` 决定 Zhisway 在哪个项目工作。启动后，界面顶部显示目标项目路径，本地权限、会话文件和日志也保存在这个项目下。[临时项目启动与使用示例](docs/superpowers/sprint-03-Agent循环/设计.md#验收)

#### 目标项目已手动复制配置

如果目标项目的 `.zhisway/config.yaml` 已经填好模型和 API Key，按 PowerShell 当前所在目录选择下面的启动方式。

**PowerShell 已在目标项目目录**

直接运行这一行。将引号里的 `C:\Projects\Zhisway` 换成你自己的 **Zhisway 源码目录**，也就是包含 Zhisway 的 `pyproject.toml` 和 `uv.lock` 的文件夹。

```powershell
uv run --project 'C:\Projects\Zhisway' --locked zhisway
```

这条命令从 `--project` 指定的目录加载程序，保留当前目录作为工作区，并读取当前目录下的 `.zhisway/config.yaml`。

**PowerShell 还在 Zhisway 源码目录**

复制下面整段命令。出现提示时，粘贴想让助手操作的目标项目路径并回车。

```powershell
$zhiswaySource = (Get-Location).Path
$targetProject = Read-Host '粘贴目标项目文件夹的完整路径'
Set-Location -LiteralPath $targetProject -ErrorAction Stop
uv run --project $zhiswaySource --locked zhisway
```

## 对话与命令

只有一条模型配置时直接进入对话。有多条时，按方向键选择「名称（模型）」，再按 `Enter` 确认。换模型时退出并重新启动，在选择界面选另一项。

- `Enter` 发送，`Shift+Enter` 换行。终端无法识别组合键时，可以用 `Ctrl+J` 换行。
- 正文边收到边显示，完成后用 Markdown 排版并显示本轮总耗时。可以滚动查看已完成的消息。
- 生成、等待工具或等待审批时，按 `Esc` 或 `Ctrl+C` 取消当前轮，回到输入框后可继续提问。工具已经写入文件时，磁盘上的改动仍然保留。
- 模型请求遇到鉴权失败、限流或网络错误时，界面会提示原因并恢复输入。
- 新请求会带上当前会话的历史。压缩后，较早的内容由摘要接续，近期消息保留原文。会话逐条保存。重启后从空会话开始，输入 `/resume` 可以接着旧对话。

| 空闲时输入 | 行为 |
| --- | --- |
| `/plan` | 切到只读计划模式。接下来可以让助手先读项目、列出修改步骤。 |
| `/do` | 切回 `default` 并立即提交执行请求，沿当前会话继续。写文件和运行命令仍按权限规则判断。 |
| `/compact` | 用当前模型尝试压缩本次会话，结果会显示压缩前后的 Token 估算值。 |
| `/resume` | 按标题关键词筛选会话，上下键选择，`Enter` 恢复，`Esc` 返回。 |
| `/memory` | 查看当前项目和用户的长期记忆索引。 |
| `/exit` | 退出并返回终端。空闲时按 `Ctrl+C` 也可退出。 |

[流式对话与终端实机记录](docs/superpowers/sprint-01-终端流式对话/验收记录.md#运行证据) · [计划模式](docs/superpowers/sprint-03-Agent循环/设计.md#计划模式) · [取消与历史提交](docs/superpowers/sprint-03-Agent循环/设计.md#调度停止与提交边界)

## 内置工具

Zhisway 默认注册以下六个工具。你可以直接用自然语言提出任务，助手按需要调用。

| 工具 | 用途 |
| --- | --- |
| `read_file` | 分段读取 UTF-8 文本，返回原始行号。`offset` 为跳过的行数，`limit` 为最多读取的行数。 |
| `write_file` | 创建 UTF-8 文件，或在读取并确认版本后覆盖已有文件。需要时创建父目录。 |
| `edit_file` | 替换或删除唯一匹配的文本片段，返回带行号的变更预览。编辑前先读取该文件。 |
| `bash` | 在项目目录运行命令，例如执行测试。返回退出码、标准输出和错误输出。Windows 使用 `cmd.exe`。 |
| `glob` | 按路径模式找文件。例如 `**/*.py` 查找项目中的 Python 文件。 |
| `grep` | 用正则表达式搜文件内容，返回匹配的路径、行号和文本。 |

例如输入「找出项目里定义 `main` 的 Python 文件，读一下入口，再告诉我它做什么」，助手可以先用 `grep` 搜索定义，再用 `read_file` 读取对应文件。需要扩展工具时，可在下文配置 MCP 服务。

需要查看 `notes.txt` 的第 2001 到 2050 行时，可以直接告诉助手行号范围。它可以用 `read_file` 的 `offset=2000`、`limit=50` 取这一段。单次仍受 2,000 行和 256 KiB 上限约束。读取后文件发生变化时，助手需要重新读取才能覆盖或编辑。

一次提问可以经历多轮调用。助手先执行一批工具，再把结果交回模型，直到给出回答或触发停止条件。界面显示当前轮次、正在运行的工具和结果摘要。命令以退出码区分成功和失败，结果很长时可见截断标记。[六个工具的参数和上限](docs/superpowers/sprint-02-工具系统/设计.md#六个工具) · [双协议工具回灌验收](docs/superpowers/sprint-02-工具系统/验收记录.md#deepseek-真实端点) · [多轮执行与停止条件](docs/superpowers/sprint-03-Agent循环/设计.md#调度停止与提交边界)

## 工具权限

对话空闲时按 `Shift+Tab`，按下表从上到下循环切换。当前模式显示在底部状态栏左侧。未配置启动模式时使用 `default`。

| 模式 | 读文件、查找和搜索 | 新建或修改文件 | 运行命令（含测试） |
| --- | --- | --- | --- |
| `default`（默认） | 直接执行 | 先询问 | 先询问 |
| `acceptEdits`（自动接受编辑） | 直接执行 | 直接执行 | 先询问 |
| `plan`（只读计划） | 直接执行 | 拒绝 | 拒绝 |
| `bypassPermissions`（跳过询问） | 直接执行 | 直接执行 | 直接执行 |

表中是无匹配权限规则时的行为。四档都执行危险命令黑名单、文件工具的项目目录边界和配置文件写保护。`plan` 的只读限制也先于允许规则生效。`bash` 从项目目录启动命令，命令进程的文件访问权限由操作系统决定。

规则按本机项目规则 `.zhisway/settings.local.yaml`、共享项目规则 `.zhisway/settings.yaml`、用户规则 `~/.zhisway/settings.yaml` 的顺序匹配。第一层命中就采用该层的决定，同层依次检查 `deny`、`ask`、`allow`。例如 `ask` 中的 `Read(notes/review/**)` 会让该目录的读取等待确认。可在配置中用 `default_mode` 设置启动模式。[权限判定与规则加载](docs/superpowers/sprint-05-权限系统/设计.md) · [权限模板](.zhisway/settings.yaml.example)

出现审批菜单时，用方向键和回车选择，或按 `1` 允许本次、`2` 永久允许、`3` 拒绝本次。文件读取、搜索与修改的审批详情显示规范化后的项目目标，分派前复核目标。永久允许会尝试把匹配这次调用的精确规则保存到 `.zhisway/settings.local.yaml`。例如默认模式下，让助手修改一个项目文件再跑测试，未命中已有规则时，编辑和测试命令会各自等待批准。[单文件修改和测试验收](docs/superpowers/sprint-05-权限系统/验收记录.md)

## 接入 MCP 工具

MCP 服务可以给助手添加工具。先按启动步骤配好模型，再在 **Zhisway 源码根目录**用以下命令启用自带的青禾示例。已有 `.zhisway.yaml` 时，将示例的 `qinghe-local` 项并入现有 `mcp_servers`。[MCP 配置模板](docs/superpowers/sprint-06-MCP/mcp-servers.example.yaml)

```powershell
if (-not (Test-Path -LiteralPath '.zhisway.yaml')) {
    Copy-Item -LiteralPath 'docs/superpowers/sprint-06-MCP/mcp-servers.example.yaml' -Destination '.zhisway.yaml'
}
uv run --locked zhisway
```

启动时留意连接和发现工具的提示。输入「调用 qinghe-local 服务获取代号」，模型先用 `tool_search` 加载该工具的定义，再调用 `mcp__qinghe-local__qinghe`。在对话区看到该工具的回执及 `代号=青禾`，即完成一次调用验证。该示例声明为只读，默认模式下无匹配规则时直接执行。其他未声明只读的 MCP 工具在默认模式下要先询问。

- 项目服务写在根目录 `.zhisway.yaml`，共用服务写在 `~/.zhisway/config.yaml` 的 `mcp_servers` 中。项目同名项整项覆盖用户项。
- MCP 工具的完整定义按需发送。模型可以用关键词搜索，或用 `select:mcp__服务名__工具名` 精确加载。选中的工具从下一次模型请求起可用，并在本次运行中保持已加载。实际调用继续按工具权限审批。
- 本机进程用 `type: stdio`、`command` 和 `args`。远程服务用 `type: http` 和 Streamable HTTP 地址。`env` 与 `headers` 的值支持 `${VAR}`，缺失变量时启动会告警并填空。
- 服务连接失败、单个工具定义无效，或定义含该服务的已知配置凭据时，程序会提示并跳过相应项。已知会话断开时，下一次工具调用会先尝试重连，验证服务身份和工具定义后继续。触发断开的调用保留原错误回执。改配置或更新工具清单时，重启程序。

[MCP 配置字段](docs/superpowers/sprint-06-MCP/设计.md#配置及凭据) · [MCP 服务级权限](docs/superpowers/sprint-06-MCP/设计.md#权限如何决定调用) · [stdio 和 HTTP 验收记录](docs/superpowers/sprint-06-MCP/验收记录.md)

## 上下文管理

- **长对话自动压缩。** 在模型条目下用 `context_window` 设置窗口大小，单位为 Token。省略或填 `0` 时，Anthropic Messages 默认 200,000，Chat Completions 默认 128,000。输入估算包含历史、系统提示、当轮提醒和工具定义，达到「窗口减 33,000」时触发自动摘要。窗口不大于 33,000 时跳过自动摘要，仍会处理大工具结果。
- **保留近期原文。** 压缩先确定要保留的近期消息，再摘要更早的对话。恢复材料按剩余窗口裁剪，文件快照标注路径和本次读取的起始行，便于按行重读。
- **主动压缩。** 空闲时输入 `/compact`。成功后界面会显示压缩前后的 Token 估算。按 `Esc` 中途取消会保留压缩前的会话。自动压缩连续失败 3 次后，本次会话暂停自动压缩，仍可尝试手动压缩。
- **接口报上下文超限。** 对能识别的超限错误，助手会尝试紧急压缩。压缩成功且仍有空间时，当前模型请求最多重试一次。
- **大工具结果落盘。** 单条工具结果超过 50,000 字节，或一组待处理结果超过 200,000 字节时，程序会尝试把大结果保存到 `.zhisway/sessions/<会话 ID>/tool-results/`。模型收到预览和重读路径。需要完整内容时，可以让助手用 `read_file` 按回执路径重读，仍受该工具的读取上限约束。文件跟随会话保留，清理过期会话时会一并移除。

[三种压缩路径和触发条件](docs/superpowers/sprint-07-上下文管理/设计.md#按模型窗口判断是否摘要) · [DeepSeek 手动压缩复验](docs/superpowers/sprint-07-上下文管理/验收记录.md#补充复验) · [真实超限和原生终端待验项](docs/superpowers/sprint-07-上下文管理/验收记录.md#仍待实机验证)

## 会话与记忆

在一个项目中输入「记住，这个项目的发布代号是青禾」。等本轮回答完成，输入 `/memory` 查看提取后的笔记标题。笔记提取在后台进行，输出由所选模型决定。使用 `/exit` 退出，在同一项目中重启。

- **接着原对话。** 输入 `/resume`，键入「发布代号」筛选首问，按 `Enter` 恢复后再追问。新消息会追加到原会话的 `.zhisway/sessions/<会话 ID>/conversation.jsonl`。应用启动时清理最后有效活动已超过 30 天且未被占用的有效存档。
- **在新对话中提问。** 直接问「这个项目的发布代号是什么？」。系统提示带项目和用户笔记索引。有候选笔记时，程序请所选模型按问题选择，首个主请求可带上相关笔记的正文。选择超时或没有合适条目时继续普通对话。
- **给每次启动规定做法。** 在项目的 `ZHISWAY.md` 写约定，例如「发布报告写明验证环境」，也可以用单独一行 `@include ./发布规范.md` 引用已有规范。重启时加载。启动目录的 `ZHISWAY.local.md` 优先，其次是项目目录链的指令，最后是用户目录的指令。

每 5 个成功回合会尝试提取长期笔记。含「记住」「记忆」「别忘」或英文整词 `remember`、`memo` 的成功回合会提前触发。项目知识和参考资料在 `.zhisway/memory/`，用户偏好和纠正反馈在 `~/.zhisway/memory/`。两级目录各用 `MEMORY.md` 列出标题和描述。[记忆系统设计](docs/superpowers/sprint-08-记忆系统/设计.md) · [复验步骤](docs/superpowers/sprint-08-记忆系统/实施计划.md) · [真实端点与终端验收](docs/superpowers/sprint-08-记忆系统/验收记录.md)

## 生命周期钩子

启动时加载 `~/.zhisway/hooks.yaml` 和项目的 `.zhisway/hooks.yaml`。在终端输入 `/hooks` 可以查看规则、来源和项目授权状态。项目 Shell 与 HTTP 动作需通过 `/hooks trust` 检查并确认。配置修改后重启，项目执行动作需重新确认。`/hooks revoke` 可以撤销当前项目的授权。

例如，`PreToolUse` 可以拒绝对指定路径的写入，`PostToolUse` 可以在成功写入 Python 文件后运行后台格式化。Plan 模式暂停 Shell 和 HTTP 动作。[配置与动作示例](examples/hooks/hooks.yaml) · [事件与授权规则](docs/superpowers/sprint-11-生命周期钩子/设计.md) · [验收记录](docs/superpowers/sprint-11-生命周期钩子/验收记录.md)

## 查看模型调用日志

在 Windows 桌面版，打开「设置 → 运行日志」，在「回合时间线」展开一个 `run_id`，查看模型请求、工具执行、审批和续答的顺序、耗时与错误。接入此功能后产生的回合，重启后可在同一工作区查询。「本会话」可查看包括旧会话在内的工具活动，「模型请求」可按状态筛选近期调用并查看 Token 用量。[运行日志设计](docs/superpowers/sprint-24-桌面处理过程/设计.md#运行日志)

在终端版，从启动 Zhisway 的目录查看 `.zhisway/logs/`。每次启动为本进程分配一个 JSONL 文件名，首次写入请求记录时才创建文件。一次模型请求对应一行。`purpose` 分别记录 `chat`（主对话）、`compact`（摘要）、`extract`（笔记提取）和 `recall`（相关笔记选择）。同一问题里的工具续答、上下文摘要和重试，各次模型调用都有独立记录。日志目录由 Git 忽略。

用 PowerShell 查看**最近写入的模型请求日志**。启动后直接输入 `/exit` 不会新建日志，此时读到的可能是上次发起模型请求时的文件。旧版本日志没有 `purpose` 字段。

```powershell
$latestLog = Get-ChildItem -LiteralPath '.zhisway/logs' -File -Filter 'model-calls-*.jsonl' -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1
if ($latestLog) {
    Get-Content -LiteralPath $latestLog.FullName -Encoding utf8
} else {
    '当前项目没有模型请求日志。'
}
```

要核对**某一次启动**的提取或召回，在同一项目、同一个 PowerShell 窗口中，先记下已有文件名。

```powershell
$previousLogs = @(Get-ChildItem -LiteralPath '.zhisway/logs' -File -Filter 'model-calls-*.jsonl' -ErrorAction SilentlyContinue |
    Select-Object -ExpandProperty Name)
```

按上文方式启动一个 Zhisway 进程，完成提问后输入 `/exit`。在此期间只运行这一个实例。回到原窗口后，读取新增文件，再查看每行的 `purpose` 和 `tool_calls`。

```powershell
$runLogs = @(Get-ChildItem -LiteralPath '.zhisway/logs' -File -Filter 'model-calls-*.jsonl' -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -notin $previousLogs })
if ($runLogs.Count -eq 0) {
    '本次启动没有新增模型请求日志。'
} else {
    $runLogs | ForEach-Object { Get-Content -LiteralPath $_.FullName -Encoding utf8 }
}
```

### 怎样读一行日志

下面是一条成功请求的示例。为方便阅读展开了缩进，文件里整条记录占一行。字段值是算例。

```json
{
  "time": "2026-01-01T09:00:00+08:00",
  "provider": "示例兼容端点",
  "model": "example-chat",
  "messages_digest": "c7169751e088b7ae",
  "n_messages": 4,
  "tool_calls": [],
  "tokens": {"prompt_tokens": 80, "completion_tokens": 67},
  "latency_ms": 2000,
  "protocol": "openai",
  "purpose": "chat",
  "prepare_ms": 5,
  "first_text_ms": 350,
  "usage_complete": true,
  "output_tokens_per_second": 33.5,
  "status": "success",
  "error_type": null,
  "error_stage": null
}
```

| 想知道什么 | 这行怎么读 |
| --- | --- |
| 何时用了哪个模型 | `time` 是带本机时区的请求开始时间。用 `provider`、`model` 和 `protocol` 区分配置项、模型和协议。 |
| 传了几条消息，有没有调工具 | `n_messages=4` 表示 Chat Completions 示例传了系统提示、首问、首答和追问。Anthropic 的系统提示是独立字段，消息数组里是 3 条。`messages_digest` 是实际消息数组的摘要。`tool_calls=[]` 表示本次响应没有发出工具调用。包含工具调用时，每项带工具名 `name` 和脱敏后的 `arguments`。 |
| 等了多久，输出多快 | 准备请求用了 5 毫秒，从开始到首段正文用了 350 毫秒，整次模型请求耗时 2,000 毫秒。全程平均输出速度是 `67 ÷ 2 = 33.5 Token/s`，计算时包含首段等待。 |
| 用了多少 Token | 输入 80 个、输出 67 个。`usage_complete=true` 表示收齐了最终计数，单项为 `null` 表示未取得该计数。用量完整性与请求状态分别记录。 |
| 请求成功了吗 | `status=success` 表示模型请求正常结束。若是 `failed`，看 `error_type` 判断原因，再看 `error_stage` 定位阶段。主动取消记为 `cancelled`。 |

例如 `status=failed`、`error_type=auth`、`error_stage=waiting` 表示请求已准备好，但在收到首段正文之前遇到了鉴权失败。其他阶段包括 `prepare`（准备请求时）和 `streaming`（已收到正文后）。[DeepSeek 实测读法](docs/superpowers/sprint-01-终端流式对话/验收记录.md#模型调用日志验收)

底部状态栏的 `↑` 和 `↓` 分别累计主对话已传给界面的输入、输出 Token。压缩、提取和召回的独立用量记在各自的日志行里。取消发生在状态栏收到用量事件之前时，JSONL 仍可能记录 SDK 已收到的计数。压缩界面中的前后 Token 数是主请求输入估算。摘要调用的日志写着 `success` 时，模型流已经正常结束，程序还会检查摘要内容和窗口预算。[取消时的用量对照](docs/superpowers/sprint-03-Agent循环/验收记录.md#状态栏与-jsonl-复验)

### 查看工具名和参数

运行上面的命令找到 `$latestLog` 后，可以只筛出带工具调用的行。

```powershell
Get-Content -LiteralPath $latestLog.FullName -Encoding utf8 |
    ForEach-Object { $_ | ConvertFrom-Json } |
    Where-Object { $_.tool_calls.Count -gt 0 } |
    Select-Object time, tool_calls |
    ConvertTo-Json -Depth 6
```

新日志中的一项形如 `{"name":"read_file","arguments":{"path":"input.txt","limit":"50"}}`。程序只保留内置工具的指定字段，遮盖已配置的模型密钥、文件正文、编辑内容和 `grep` 正则。命令参数只保留固定的常用测试命令，例如 `python -m unittest -q`，其他命令记为 `[redacted]`。工具批次不完整、SDK 请求失败或取消、参数超过日志输入上限或无法解析为 JSON 对象，或调用的是 MCP 等扩展工具时，参数记为 `null`。日志记录的是模型提出的调用，工具仍会校验范围，例如 `"limit": 2001` 可记为 `"limit": "2001"`，随后由读取工具拒绝。旧文件仍保留生成时的名称数组。[工具日志字段](docs/superpowers/sprint-02-工具系统/设计.md#当前日志中的工具调用)

实测中，一次 DeepSeek 会话的第 1、3、5 行分别记录读取 `input.txt`、写入 `output.txt` 和运行 `python -m unittest -q`。这些行说明模型请求了什么。确认实际执行时，再核对工具回执、目标文件和命令退出码。[DeepSeek 三工具日志实测](docs/superpowers/sprint-02-工具系统/验收记录.md#deepseek-三工具日志实测)

### 系统提示词与缓存

对话请求会带上固定系统提示词和可用的工作目录、平台、机器架构、命令 Shell、日期及 Git 改动数量等环境信息。固定提示词约束授权、工具使用和完成前验证。计划模式会额外加上只读和等待执行的提醒。缓存用量以模型接口返回为准。配置好模型后，可从源码根目录运行 `uv run --locked python examples/smoke.py --provider 0`，用第一条模型配置发两次真实请求，查看 `cache_write`（缓存写入）和 `cache_read`（缓存读取）各是多少 Token。[系统提示词和两种协议的缓存格式](docs/superpowers/sprint-04-系统提示词/设计.md) · [已观察到的缓存命中和待验项](docs/superpowers/sprint-04-系统提示词/验收记录.md#deepseek-实测)

## 运行工具评测

在 Zhisway 源码目录打开 PowerShell，按[上文](#3-填写自己的-deepseek-api-key)填好本地配置。评测会使用 `.zhisway/config.yaml` 中第一项指向 DeepSeek 官方 HTTPS 端点的 `openai` 配置，发起真实请求。

已经激活项目的 Python 虚拟环境时，直接运行。

```powershell
python -m common.eval_harness --evalset evalset_public.jsonl --module app --func answer
```

平时用 uv 启动 Zhisway 的话，可以在同一个目录运行。

```powershell
uv run --locked python -m common.eval_harness --evalset evalset_public.jsonl --module app --func answer
```

[公开题集](evalset_public.jsonl)固定为 9 题。每道题用新会话和新临时目录，通过现有的 `Agent.run()` 调用真实工具。评测只批准本题预定的写入或测试命令，运行后自动清理临时目录。

| 任务 | 题数 | 通过条件 |
| --- | ---: | --- |
| 读文件 | 3 | 实际执行 `read_file`，读取回执和最终回复都与文件内容一致。 |
| 写文件 | 3 | 实际执行 `write_file`，落盘的 UTF-8 字节与题目要求完全一致。 |
| 跑测试 | 3 | 实际执行 `bash` 中的 `python -m unittest -q`，退出码、测试数和结果符合预期，模型也正确报告这三项。 |

最后一行 JSON 的 `passed` 和 `total` 是通过数和总题数，`failures` 列出未通过题目的编号与原因，`cases` 保留每题结果。测试题还记录实际取得的 `exit_code` 和 `tests_run`。评测进程退出码 `0` 表示全部通过，`1` 表示至少一题失败，`2` 表示命令或题集有问题。在 PowerShell 中可以用 `$LASTEXITCODE` 查看这次的退出码。

## 项目文档

桌面界面和 Electron 宿主位于 [frontend/](frontend/)。本机服务入口位于 [backend/serve.py](backend/serve.py)，桌面 API、终端入口和共用 Python 核心位于 [backend/src/zhisway/](backend/src/zhisway/)。源码开发时可从仓库根目录安装依赖并启动。

[项目路线图](docs/roadmap.md)汇总各阶段的交付范围和验收进度。可从仓库根目录运行 `uv run --locked pytest -q` 复验自动化用例。
