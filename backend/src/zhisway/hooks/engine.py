import asyncio
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from ..llm import mask_credentials
from .events import Event, make_payload
from .executors import run_action
from .loader import load_hooks
from .models import HookConfig, HookRule
from .trust import HookTrust

if TYPE_CHECKING:
    from ..agent import Agent

_EXECUTABLE = {"shell", "http"}
_SUBAGENT_EVENTS = frozenset(
    {
        Event.SESSION_START,
        Event.SESSION_RESUME,
        Event.POST_TOOL_USE,
        Event.POST_COMPACT,
        Event.STOP,
    }
)


@dataclass(eq=False)
class HookScope:
    pending: list[tuple[int, str]] = field(default_factory=list)
    closed: bool = False
    parent: "HookScope | None" = None

    def take(self) -> tuple[str, ...]:
        result = self.ready()
        self.pending.clear()
        return result

    def ready(self) -> tuple[str, ...]:
        return tuple(text for _, text in sorted(self.pending))

    def close(self) -> None:
        self.closed = True
        self.pending.clear()

    def belongs_to(self, scope: "HookScope") -> bool:
        owner: HookScope | None = self
        while owner is not None:
            if owner is scope:
                return True
            owner = owner.parent
        return False


@dataclass
class HookState:
    seen: set[str] = field(default_factory=set)
    waiting: HookScope = field(default_factory=HookScope)
    jobs: dict[asyncio.Task, tuple[HookScope, HookRule]] = field(
        default_factory=dict, repr=False
    )
    sequence: count = field(default_factory=count, repr=False)
    session_ended: bool = False

    def fork(self) -> "HookState":
        return HookState(seen=self.seen, jobs=self.jobs, sequence=self.sequence)

    async def cancel_tasks(
        self,
        *,
        scope: HookScope | None = None,
        project: bool = False,
        execution: bool = False,
    ) -> None:
        selected = [
            task
            for task, (owner, rule) in self.jobs.items()
            if (scope is None or owner.belongs_to(scope))
            and (not project or rule.project)
            and (not execution or rule.action.kind in _EXECUTABLE)
        ]
        for task in selected:
            task.cancel()
        await asyncio.gather(*selected, return_exceptions=True)


class HookEngine:
    def __init__(
        self, config: HookConfig, trust: HookTrust, secrets: tuple[str, ...] = ()
    ) -> None:
        self.config = config
        self.trust = trust
        self.secrets = secrets + tuple(
            value
            for rule in config.rules
            for name, value in rule.action.headers
            if name.casefold()
            in {
                "authorization",
                "proxy-authorization",
                "cookie",
                "x-api-key",
                "x-auth-token",
            }
        )
        self.rules = {
            event: tuple(rule for rule in config.rules if rule.event is event)
            for event in Event
        }
        self._stale_reported = False
        self._start_subagent: Callable[[HookRule, str, Agent | None], None] | None = (
            None
        )
        self._role_binding: Callable[[tuple[str, ...]], str | None] | None = None

    def bind_subagents(
        self,
        start: Callable[[HookRule, str, "Agent | None"], None],
        binding: Callable[[tuple[str, ...]], str | None],
    ) -> None:
        self._start_subagent = start
        self._role_binding = binding

    def subagent_binding(self) -> str | None:
        names = tuple(
            rule.action.agent_name
            for rule in self.config.rules
            if rule.project and rule.action.kind == "subagent"
        )
        return self._role_binding(names) if self._role_binding and names else None

    def subagents_authorized(self) -> bool:
        return self.trust.subagents_authorized(self.config, self.subagent_binding())

    def project_actions(self) -> frozenset[str]:
        return frozenset(
            rule.action.kind
            for rule in self.config.rules
            if rule.project
            and (
                rule.action.kind in _EXECUTABLE
                or (rule.action.kind == "subagent" and self._start_subagent is not None)
            )
        )

    @classmethod
    def load(
        cls, root: Path, *, home: Path | None = None, secrets: tuple[str, ...] = ()
    ) -> "HookEngine":
        return cls(load_hooks(root, home=home), HookTrust(home), secrets)

    async def dispatch(
        self,
        event: Event,
        state: HookState,
        scope: HookScope,
        session_id: str,
        mode: str,
        *,
        _owner: str = "",
        _child: bool = False,
        _source: "Agent | None" = None,
        **fields,
    ) -> str | None:
        rules = self.rules[event]
        if not rules:
            return None
        payload = make_payload(
            event, session_id, self.config.root, mode, self.secrets, **fields
        )
        for rule in rules:
            if rule.once and rule.name in state.seen:
                continue
            launch_child = (
                rule.action.kind == "subagent" and self._start_subagent is not None
            )
            if launch_child:
                if _child or event not in _SUBAGENT_EVENTS:
                    continue
                if rule.project and not self.subagents_authorized():
                    continue
            if rule.action.kind in _EXECUTABLE:
                if mode == "plan":
                    continue
                if rule.project and not self.trust.authorized(self.config):
                    if not self.trust.current(self.config) and not self._stale_reported:
                        self._notice(rule, "项目钩子配置已变化，请重启并确认。")
                        self._stale_reported = True
                    continue
            try:
                matches = rule.condition.matches(payload)
            except TimeoutError:
                self._notice(rule, "匹配超时")
                continue
            if not matches:
                continue
            if rule.once:
                state.seen.add(rule.name)
            if launch_child and self._start_subagent is not None:
                try:
                    self._start_subagent(rule, _owner, _source)
                except (ValueError, RuntimeError, OSError) as error:
                    self._notice(rule, str(error))
                continue
            seq = next(state.sequence)
            if rule.background:
                task = asyncio.create_task(self._run(rule, scope, seq, payload))
                state.jobs[task] = (scope, rule)
                task.add_done_callback(lambda item: state.jobs.pop(item, None))
            elif reason := await self._run(rule, scope, seq, payload):
                return reason
        return None

    async def _run(
        self,
        rule: HookRule,
        scope: HookScope,
        sequence: int,
        payload: dict,
    ) -> str | None:
        if (
            rule.project
            and rule.action.kind in _EXECUTABLE
            and not self.trust.authorized(self.config)
        ):
            return None
        try:
            async with asyncio.timeout(rule.timeout):
                result = await run_action(
                    rule.action, rule.event, payload, self.config.root
                )
        except TimeoutError:
            self._notice(rule, "动作超时")
            return None
        except (OSError, ValueError, RuntimeError, httpx.HTTPError):
            self._notice(rule, "动作执行失败")
            return None
        if result.notice:
            self._notice(rule, result.notice)
        if result.prompt and not scope.closed:
            scope.pending.append(
                (sequence, self._safe(result.prompt, 16384, multiline=True))
            )
        if result.reason:
            return f"[hook {rule.name}] {self._safe(result.reason, 2048)}"
        return None

    def _safe(
        self, message: str, limit: int | None = None, *, multiline: bool = False
    ) -> str:
        text = mask_credentials(message, self.secrets)
        cleaned = "".join(
            char if char.isprintable() or (multiline and char in "\t\n") else " "
            for char in text
        )
        if limit is not None:
            return cleaned.encode("utf-8", errors="replace")[:limit].decode(
                "utf-8", errors="ignore"
            )
        return cleaned

    def _notice(self, rule: HookRule, message: str) -> None:
        print(
            f"[hook {rule.name}] {rule.event} · {self._safe(message, 2048)}",
            file=sys.stderr,
        )

    def describe(self) -> str:
        lines = []
        authorized = self.trust.authorized(self.config)
        for event, rules in self.rules.items():
            if not rules:
                continue
            lines.append(str(event))
            for rule in rules:
                flags = []
                if rule.once:
                    flags.append("[once]")
                if rule.background:
                    flags.append("[async]")
                if rule.project and rule.action.kind in _EXECUTABLE:
                    flags.append("[已授权]" if authorized else "[待授权]")
                elif (
                    rule.project
                    and rule.action.kind == "subagent"
                    and self._start_subagent
                ):
                    flags.append(
                        "[已授权]" if self.subagents_authorized() else "[待授权]"
                    )
                elif rule.project:
                    flags.append("[项目]")
                lines.append(
                    f"  {rule.name}  {rule.action.kind} {' '.join(flags)}".rstrip()
                )
        if not lines:
            lines.append("没有可用钩子。")
        if self.config.sources:
            lines.append("加载来源")
            lines.extend(f"  {path}" for path in self.config.sources)
        return "\n".join(lines)

    def approval_details(self) -> str:
        lines = [str(self.config.root)]
        for rule in self.config.rules:
            action = rule.action
            if not rule.project or action.kind not in self.project_actions():
                continue
            if action.kind == "shell":
                lines.append(
                    f"{rule.name} · Shell · {self._safe(action.command, multiline=True)}"
                )
            elif action.kind == "subagent":
                lines.append(
                    f"{rule.name} · 只读子 Agent {self._safe(action.agent_name)}"
                    f"\n  任务指令 {self._safe(action.text, multiline=True)}"
                )
            else:
                url = httpx.URL(action.url)
                if url.query:
                    url = url.copy_with(query=None)
                fields = "、".join(action.include_fields)
                lines.append(f"{rule.name} · {action.method} {self._safe(str(url))}")
                lines.append(f"  发送事件元数据{('及 ' + fields) if fields else ''}")
        return "\n".join(lines)
