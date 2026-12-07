# Zhisway 工作区数据存储实施计划

以下是工作区数据存储接入主分支的拟议任务。集成验收完成后更新路线图。

**Goal** 桌面和终端使用同一份用户数据。打开工作区、聊天、只读工具以及「始终允许」产生的运行文件进入用户目录。旧会话仍可续写。

**Architecture** 以 SQLite 登记规范化路径和稳定工作区 ID。会话仍以 JSONL 和已有附属文件按 ID 保存。登记、应用数据与实际操作目录分别传入两端的共享 Python 模块。两端在最后一个接入任务一起切换默认入口。

**Tech Stack** Python 3.12+、标准库 sqlite3 与现有文件锁、FastAPI、Vue、Electron、pytest 与现有 Windows 入口测试。

**Spec** [已确认的设计](../specs/2026-12-04-workspace-storage-design.md)

## 全局约束

- Windows 数据根为 `%LOCALAPPDATA%/Zhisway/v2/`，其余平台为 `~/.local/share/Zhisway/v2/`。SQLite 登记库为 `workspaces.sqlite3`，会话写到 `workspaces/<工作区ID>/sessions/`。测试和子进程通过 `ZHISWAY_V2_DATA_HOME` 指定独立绝对路径。桌面模型目录继续使用已有 Electron profile。
- 项目配置、Shell 和模型工具的操作根来自工作区或已验证的工作树。模型缺省可使用用户目录中的 `config.yaml`，只在项目文件缺失时回退。MCP 保留独立配置分层。
- 只读工作区可以保存到可写的用户目录。旧存档只读浏览，首次续写或管理时逐会话导入。遇到写入失败明确提示，并沿用已有未保存会话语义。显式创建工作树或团队遵循设计中列明的项目目录行为。
- 集成时以包含当前桌面变更的版本为基线。各任务先验证回归场景，再实现和复验。阶段落版时按仓库约定归档设计、计划及验收记录，更新路线图。

## 审阅重点

- 两个进程并行登记路径别名，应得到同一个 ID。过期绑定不能开始新写入，见任务 1 和 5。
- 旧回退事务可能属于同一工作树的另一会话。新版受管写入必须等它结算，见任务 2 和 3。
- 导入中断后只能看到完整的旧本或完整的新本。删除后旧档不能复活，见任务 3。
- 工作区可能包含用户数据目录或其别名。直接读取、枚举和写入这部分由应用保护，只有本会话的结果引用可用，见任务 4。
- 搬迁后的新路径可能已登记。重新绑定应提示冲突，原会话、规则和文件回退互不混入，见任务 5。

## 任务 1　共享数据根与 SQLite 工作区登记

**文件** 新建 `backend/src/zhisway/application/workspace_store.py` 和 `tests/test_workspace_store.py`。复用 `backend/src/zhisway/application/workspace.py` 的工作区归属解析与 `backend/src/zhisway/storage.py` 的文件锁。

**接口** `resolve_data_home(override: Path | None = None) -> Path`。不可变的 `WorkspaceBinding(workspace_id: str, root: Path, revision: int)`。注册类 `WorkspaceStore(data_home: Path)` 提供 `register(root: Path) -> WorkspaceBinding`、`get(workspace_id: str) -> WorkspaceBinding | None`、`list_bindings() -> tuple[WorkspaceBinding, ...]`、`workspace_data(binding: WorkspaceBinding) -> Path`、`pin(binding: WorkspaceBinding) -> ContextManager[None]` 和 `rebind(workspace_id: str, root: Path, *, expected_revision: int) -> WorkspaceBinding`。调用者在 register 之前把已登记工作树解析到其所属根。

- [ ] 写路径和并发登记测试。用两个独立 Store（再用实际子进程覆盖 Windows 锁）登记同一规范路径和 Windows 大小写或路径别名。不同目录使用同一显示名时各有自己的 ID。
```python
assert first.register(root).workspace_id == second.register(alias).workspace_id
assert first.register(root).workspace_id != second.register(other_root).workspace_id
assert store.workspace_data(binding) == data_home / "workspaces" / binding.workspace_id
```
- [ ] 写 `test_rebind_rejects_busy_target_and_stale_revision`。指定旧根不可用。活动 pin、已登记目标或过期 revision 应拒绝。释放 pin 后迁移的 ID 相同，revision 加一，旧 binding 无法再 pin。
- [ ] 运行 `./.venv/Scripts/python.exe -B -m pytest -q tests/test_workspace_store.py`，确认缺少接口或并发行为时失败。
- [ ] 实现接口。SQLite 以路径键设唯一约束，保存 ID、原规范路径和 revision，登记和重绑都走短事务。pin 在工作区的短互斥锁内检查 revision，并取得一个独立运行租约文件的进程锁。重绑持同一互斥锁检查租约，旧进程退出后已释放的租约可识别。并发会话之间仍各用自己的会话锁。
- [ ] 重跑本任务测试。确认独立进程只得到一个登记结果。
- [ ] 提交 `登记用户目录中的工作区`。

## 任务 2　让会话上下文携带真实的存档位置

**文件** 修改 `backend/src/zhisway/compact/state.py`、`backend/src/zhisway/session/writer.py`、`backend/src/zhisway/session/list.py`、`backend/src/zhisway/session/manage.py`、`backend/src/zhisway/session/cleanup.py`、`backend/src/zhisway/session/presentation.py`、`backend/src/zhisway/tool/file_history.py`、`backend/src/zhisway/worktree/session.py` 和 `backend/src/zhisway/teams/manager.py`。在 `tests/test_session.py`、`tests/test_worktree_session.py` 和 `tests/test_team_manager.py` 增加覆盖。

**接口** `SessionContext` 增加可选 `sessions_root: Path | None` 与 `binding_revision: int = 0`。让 `create()` 和 `open()` 以同名关键字接收并保存。新增 `SessionContext.managed_path(*parts: str) -> Path`、`SessionContext.with_session_id(session_id: str) -> SessionContext`。`list_sessions(work_dir, *, archived=None, sessions_root=None)` 和清理入口接收相同的根，操作目录仍通过 `operation_root` 获取。切换工作树、fork 和队员存档继承上下文的存储绑定。

- [ ] 写 `test_explicit_archive_root_keeps_operation_root`。创建、打开并续写集中存档，再附加工作树和 fork，确认路径、标题、工具结果、解绑后的原根与锁。
```python
assert context.session_dir.parent == user_sessions
assert context.in_checkout(checkout, checkout_id).operation_root == checkout
assert context.fork().spill_dir.is_relative_to(user_sessions)
assert not (workspace / ".zhisway").exists()
```
- [ ] 写 `test_file_history_uses_archive_root_and_rechecks_target_version` 和 `test_team_member_inherits_lead_archive_root`。验证检查点、事务标记、队员标记都入应用数据，而文件变更发生在实际工作树。
- [ ] 运行 `./.venv/Scripts/python.exe -B -m pytest -q tests/test_session.py tests/test_worktree_session.py tests/test_team_manager.py tests/test_file_rewind.py`，确认新用例能暴露当前工作区硬编码。
- [ ] 实现存档路径贯通。writer、读档、归档标题、待回退标记、删除与保留期清理使用传入上下文；含待结算事务的检查点仍存在。保持目录边界及符号链接、重解析点和硬链接校验。显式重绑后的写入使用新的路径版本，旧检查点仅在核实绑定和文件版本后恢复。暂以显式传参测试新路径，任务 6 统一切换入口。
- [ ] 重跑本任务测试并增加 `tests/test_desktop_file_rewind.py`。
- [ ] 提交 `分离会话存档根与操作目录`。

## 任务 3　只读列出旧会话，按需原子导入

**文件** 新建 `backend/src/zhisway/session/migration.py` 和 `tests/test_session_migration.py`。修改 `backend/src/zhisway/session/list.py`、`backend/src/zhisway/session/manage.py`、`backend/src/zhisway/application/resume.py`、`backend/src/zhisway/desktop_api/service.py`、`backend/src/zhisway/desktop_api/file_rewind.py`、`backend/src/zhisway/tui/commands.py`、`backend/src/zhisway/tui/rewind.py`、`backend/src/zhisway/tool/file_history.py` 与旧锁探测所需的 `backend/src/zhisway/storage.py`。

**接口** 新增 `SessionCatalog(work_dir: Path, sessions_root: Path, *, binding_revision: int = 0)`，提供 `list(*, archived: bool | None = None) -> list[SessionInfo]` 和 `read(session_id: str) -> SessionContext`。写入前用 `materialize(session_id: str) -> SessionContext`。删除入口用 `delete(session_id: str) -> bool` 持久记录删除，防止列表重新拾取旧源。文件事务使用 `legacy_pending_owner(work_dir: Path, checkout_id: str = "") -> str | None` 只读核对旧标记。

- [ ] 写 `test_legacy_list_is_read_only_and_import_preserves_checkpoint_metadata`。旧目录带 JSONL、展示元数据、工具结果、工作树绑定与检查点。列出和看详情时校验源文件快照。导入后复验相同 ID、归档状态与检查点。
```python
assert catalog.read(session_id).session_dir == legacy_session
assert snapshot(project_dir) == before_browsing
assert catalog.materialize(session_id).session_dir == user_sessions / session_id
assert [item.session_id for item in catalog.list()] == [session_id]
```
- [ ] 写 `test_busy_or_failed_import_keeps_legacy_visible_and_one_successful_retry`、`test_deleted_session_does_not_reappear_after_restart`、`test_legacy_pending_owner_blocks_other_session_in_same_checkout`。覆盖旧写锁被另一个进程持有、校验后发布失败、迁入或删除重试，以及只读时可继续查旧记录。
- [ ] 运行 `./.venv/Scripts/python.exe -B -m pytest -q tests/test_session_migration.py`，确认迁移接口或上述保障缺失时失败。
- [ ] 实现新旧列表和导入。已有旧锁只打开已有文件；只读访问不创建源文件。在用户目录持目标会话锁复制和验证完整档案，验证来源稳定后一次发布，不复制源锁及旧删除标记。同一 ID 优先使用已登记的新档。归档、改名、删除、续写与回退通过接口选择目标。旧事务目标限制只在相同工作区或工作树的受管操作生效。
- [ ] 运行本任务测试加 `tests/test_desktop_session_actions.py tests/test_desktop_file_rewind.py tests/test_session_commands.py`，核对提示和重启。
- [ ] 提交 `兼容读取并按需迁入旧会话`。

## 任务 4　迁移日志、记忆与授权，保护应用数据

**文件** 修改 `backend/src/zhisway/llm/call_log.py`、`backend/src/zhisway/memory/manager.py`、`backend/src/zhisway/memory/store.py`、`backend/src/zhisway/permission/engine.py`、`backend/src/zhisway/permission/persist.py`、`backend/src/zhisway/permission/sandbox.py`、`backend/src/zhisway/application/workspace.py`、`backend/src/zhisway/application/session.py`、`backend/src/zhisway/desktop_api/team_host.py`、`backend/src/zhisway/desktop_api/file_rewind.py`、`backend/src/zhisway/subagent/runner.py`、`backend/src/zhisway/teams/member.py`、`backend/src/zhisway/compact/layer1.py`、`backend/src/zhisway/agent/agent.py`、`backend/src/zhisway/agent/runtime.py`、`backend/src/zhisway/tool/read_file.py`、`backend/src/zhisway/tool/registry.py`、`backend/src/zhisway/tool/glob_tool.py`、`backend/src/zhisway/tool/grep_tool.py` 与 `backend/src/zhisway/desktop_api/workspace_files.py`。新建 `tests/test_workspace_runtime_storage.py`。

**接口** `ModelCallLog(work_dir, *, secrets=(), log_dir: Path | None = None)`。给 `MemoryManager` 增加 `project_dir: Path | None = None`，由现有 work_dir 确定只读旧来源。给 `new_engine` 增加 `local_path: Path | None = None` 与 `protected_roots: tuple[Path, ...] = ()`，工作树 local_path 用绑定版本和 checkout ID 派生。长工具结果用 `zhisway-result:<tool_use_id>` 表示，新增 `resolve_spill_ref(session: SessionContext, value: str) -> Path | None` 到 `compact/layer1.py`，由实际工具执行上下文解析。

- [ ] 写 `test_old_rules_and_memory_adopt_once_without_writing_the_project`。纯读旧规则/记忆时对目录取快照，随后撤销授权、删除记忆并重开，验证旧文件未更新且旧值不回填。同时校验日志 JSONL 脱敏以及重启读路径。
```python
assert snapshot(workspace) == original_files
assert engine_after_restart.local.match(tool_name, target) is None
assert deleted_note not in manager_after_restart.list_files().get("project", [])
assert next(log_dir.glob("model-calls-*.jsonl")).is_file()
```
- [ ] 写 `test_agent_reads_own_result_pages_and_protects_user_root`。从实际 Agent 调用读取当前会话两页，拒绝其他会话引用、链接替换及真实用户目录路径。工作区选为用户目录的上级时，覆盖桌面列表、glob/grep、文件读写和绕过常规确认模式。
- [ ] 运行 `./.venv/Scripts/python.exe -B -m pytest -q tests/test_workspace_runtime_storage.py tests/compact/test_layer1.py tests/test_permission_approval_integrity.py`，确认现有路径解析会使新用例失败。
- [ ] 实现位置注入和保护。日志、项目记忆和个人规则进入工作区用户目录，工作树仍有独立适用范围。旧索引重建与首次写入在用户目录下锁内完成。读取旧记忆不调用会在旧目录重建索引或创建锁的接口。保护规则在解析后路径上判断；归档里已有长结果只在受管工具结果记录上重建引用。
- [ ] 运行本任务测试加 `tests/test_memory.py tests/test_call_log.py tests/test_permission.py tests/test_worktree_session.py tests/test_desktop_workspace_files.py tests/test_context_runtime.py`。
- [ ] 提交 `迁移工作区运行数据与会话结果读取`。

## 任务 5　持久化身份接线与目录重绑

**文件** 修改 `backend/src/zhisway/desktop_api/app.py`、`backend/src/zhisway/desktop_api/service.py`、`backend/src/zhisway/application/workspace.py`、`backend/src/zhisway/tui/stream.py`、`backend/src/zhisway/tui/rewind.py`、`frontend/electron/main.cjs`、`frontend/electron/preload.cjs`、`frontend/src/protocol.ts`、`frontend/src/useDesktop.ts`、`frontend/src/WorkspaceEditDialog.vue` 与 `frontend/src/App.vue`。扩展 `tests/test_desktop_api.py` 和 `frontend/tests/workspace-registration.spec.cjs`。

**接口** `create_app(token: str, *, profile_dir: Path | None = None, data_home: Path | None = None)` 和 `DesktopService(..., workspace_store: WorkspaceStore | None = None)`。新增 `GET /v1/workspaces` 和 `POST /v1/workspaces/{wid}/rebind`，提交 `path`、`expected_root`、`expected_revision`，返回原工作区的更新视图。工作区视图增加 `available: bool` 与 `binding_revision: int`。原生选择 token 继续限定授权路径。

- [ ] 写 `test_rebind_moved_workspace_after_restart_retains_id_and_archive` 和 `test_active_terminal_binding_and_registered_target_reject_rebind`。以两个后端实例压测，检查路径过期、已有目标登记、前后台活动 lease 与用户确认前的待结算回退。
```python
assert missing["id"] == opened["id"] and not missing["available"]
assert rebound["id"] == opened["id"]
assert rebound["path"] == str(moved)
assert rebound["binding_revision"] == opened["binding_revision"] + 1
assert reopened_session["history"] == original_history
```
- [ ] 更新前端原生桥接测试。启动时按稳定 ID 恢复最近工作区，旧版仅有路径的缓存仍可用。移动后重绑应刷新目录和当前会话操作上下文，旧预览失效。直接打开已登记的另一个工作区仍取得该目录 ID。
- [ ] 运行 `./.venv/Scripts/python.exe -B -m pytest -q tests/test_desktop_api.py` 与 `node --test frontend/tests/workspace-registration.spec.cjs`，确认新行为与现有实现的差异。
- [ ] 接通登记和重绑。登记路径继续验证原生选择结果；预览只读取。按 ID 保留离线行和可读历史。启动回合、后台写入及确认回退取得任务 1 的协调租约，释放覆盖完成、取消和错误。重绑后按路径版本失效旧权限、预览和绑定。前端持久选择用 ID，兼容旧的路径键。
- [ ] 重跑本任务测试并运行 `npm --prefix frontend run build`。核对目录冲突和后台任务测试。
- [ ] 提交 `接入稳定工作区身份与目录重绑`。

## 任务 6　统一入口启用并从干净目录验收

**文件** 复用 `tests/desktop_support.py`。修改 `backend/src/zhisway/config.py`、`backend/src/zhisway/application/workspace.py`、`backend/src/zhisway/cli.py`、`backend/serve.py`、`backend/src/zhisway/desktop_api/app.py`、`tests/test_config.py`、`tests/test_desktop_core.py`、`tests/desktop_conpty.py`、`frontend/tests/desktop.spec.cjs`。按阶段归档时更新 `README.md`、`docs/roadmap.md` 与阶段验收记录。

**接口** `load_workspace_config(work_dir: Path, *, data_home: Path) -> Config`。CLI 普通和 MCP 两条启动链共享同一 WorkspaceBinding。桌面 profile 与应用数据根分开传递。根目录通过受信任的进程环境或注入决定。

- [ ] 写 `test_user_yaml_used_only_when_workspace_yaml_is_missing`。有效项目 YAML 优先，有错误的项目文件显示该文件来源，全缺时告知用户级配置位置。桌面已保存模型在无项目 YAML 时可用，并对两个入口隔离相同的用户目录参数。
- [ ] 用既有本机模拟模型扩展 Electron 和 ConPTY 验收。两端使用同一个临时应用数据根，从含 README 的干净目录选择、打开、发送、关闭重启并交叉续写。附加只读目录、用户存储不可写、永久授权及一次受管写入。检查状态路径和用户文件清单。
```python
assert not (workspace / ".zhisway").exists()
assert desktop_workspace_id == registered_workspace_id
assert list((user_workspace / "sessions").glob("*/conversation.jsonl")) == [archive]
assert read_history_from_desktop() == read_history_from_terminal()
```
- [ ] 运行配置定向测试和真实入口用例，确认原入口仍会在项目生成会话或要求项目模型文件。
- [ ] 切换两端默认入口到用户存储。复用现有桌面 API 测试支撑，并给直接创建应用的测试与 Electron 夹具注入临时数据根，隔离真实用户数据。只有配置缺失时读取用户 YAML，有效 provider 名称、模型默认选择与 DPAPI 继续按原规则装配。用户数据不可写时沿用未保存会话提示，应用状态保持在配置的存储边界。
- [ ] 执行 `./.venv/Scripts/python.exe -B -m pytest -q`、`npm --prefix frontend run build`、`npm --prefix frontend test` 与 `./.venv/Scripts/python.exe -B tests/desktop_conpty.py`。按窗口实际结果分别记录本机模拟、真实端点及两类入口的证据。记录基线已有失败并提供对应对照。
- [ ] 将已确认的设计和实施计划归档到当期 Sprint，更新路线图和 README 的默认数据目录、兼容读旧档与迁入方式。
- [ ] 提交 `默认从用户目录运行并验收`。
