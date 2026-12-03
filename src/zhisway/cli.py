import asyncio
import sys
from pathlib import Path

from . import __version__
from .command.registry import RegistrationError
from .compact.state import SessionContext
from .config import ConfigError, ProviderConfig, TeamConfig, WorktreeConfig, load
from .hooks.engine import HookEngine
from .instructions import load_instructions
from .llm.call_log import ModelCallLog
from .mcp.config import Config as McpConfig
from .mcp.config import load_config as load_mcp_config
from .mcp.config import warn
from .mcp.manager import Manager
from .mcp.search import ToolSearch
from .memory import MemoryManager
from .permission.engine import new_engine
from .skills.service import SkillService
from .subagent.catalog import Catalog
from .tool import Registry, new_default_registry
from .tui.app import ZhiswayApp
from .tui.view import NoAltScreenDriver


def _launch_paths(cwd: Path) -> tuple[Path, Path | None]:
    for parent in cwd.parents:
        if parent.name != "worktrees" or parent.parent.name != ".zhisway":
            continue
        root = parent.parent.parent
        if (root / ".git").exists():
            return root, cwd
    return cwd, None


def main() -> None:
    if sys.argv[1:] == ["--version"]:
        print(f"Zhisway {__version__}")
        return

    work_dir, initial_worktree = _launch_paths(Path.cwd().resolve())
    try:
        config = load(work_dir / ".zhisway" / "config.yaml")
    except ConfigError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None

    secrets = tuple(provider.api_key for provider in config.providers)
    call_log = ModelCallLog(work_dir, secrets=secrets)
    try:
        mcp = load_mcp_config(work_dir)
        if mcp.servers:
            asyncio.run(
                _run_with_mcp(
                    config.providers,
                    work_dir,
                    call_log,
                    mcp,
                    subagent_background=config.enable_subagent_background,
                    worktree_config=config.worktree,
                    initial_worktree=initial_worktree,
                    team_config=config.teams,
                )
            )
        else:
            _app(
                config.providers,
                work_dir,
                call_log,
                new_default_registry(work_dir),
                subagent_background=config.enable_subagent_background,
                worktree_config=config.worktree,
                initial_worktree=initial_worktree,
                team_config=config.teams,
            ).run()
    except KeyboardInterrupt:
        return
    except RegistrationError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None
    except Exception:  # noqa: BLE001
        print("无法启动 Zhisway，请检查终端环境和模型配置。", file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        call_log.close()


def _app(
    providers: list[ProviderConfig],
    work_dir: Path,
    call_log: ModelCallLog,
    registry: Registry,
    mcp_manager: Manager | None = None,
    *,
    subagent_background: bool = True,
    worktree_config: WorktreeConfig | None = None,
    initial_worktree: Path | None = None,
    team_config: TeamConfig | None = None,
) -> ZhiswayApp:
    secrets = tuple(p.api_key for p in providers)
    return ZhiswayApp(
        providers,
        registry,
        driver_class=NoAltScreenDriver,
        call_log=call_log,
        permission_engine=new_engine(work_dir),
        session=SessionContext.create(work_dir),
        instructions=load_instructions(work_dir),
        memory=MemoryManager(work_dir, secrets=secrets),
        mcp_manager=mcp_manager,
        skills=SkillService(work_dir, registry),
        hooks=HookEngine.load(work_dir, secrets=secrets),
        catalog=Catalog.load(
            work_dir,
            model_names={
                name
                for provider in providers
                for name in (provider.name, provider.model)
            },
        ),
        subagent_background=subagent_background,
        worktree_config=worktree_config,
        initial_worktree=initial_worktree,
        team_config=team_config,
    )


async def _run_with_mcp(
    providers: list[ProviderConfig],
    work_dir: Path,
    call_log: ModelCallLog,
    config: McpConfig,
    *,
    subagent_background: bool = True,
    worktree_config: WorktreeConfig | None = None,
    initial_worktree: Path | None = None,
    team_config: TeamConfig | None = None,
) -> None:
    registry = new_default_registry(work_dir)
    launch = {}
    if worktree_config is not None:
        launch["worktree_config"] = worktree_config
    if initial_worktree is not None:
        launch["initial_worktree"] = initial_worktree
    if team_config is not None:
        launch["team_config"] = team_config
    async with Manager(config, work_dir) as manager:
        for tool in manager.tools():
            try:
                registry.register(tool, deferred=True)
            except ValueError:
                warn("跳过与已注册工具同名的 MCP 工具")
        if registry.pending_names():
            registry.register(ToolSearch(registry))
        await _app(
            providers,
            work_dir,
            call_log,
            registry,
            manager,
            subagent_background=subagent_background,
            **launch,
        ).run_async()
