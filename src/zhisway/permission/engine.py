import json
from dataclasses import dataclass, replace
from pathlib import Path

from ..llm import ToolCall
from ..tool import parse_arguments
from . import Category, Decision, Mode, parse_mode
from .blacklist import hits_blacklist
from .persist import store_allow, update_settings
from .rule import RuleSet, mcp_exact_rule, parse_rule, persistent_pattern
from .sandbox import (
    is_protected_setting,
    project_target,
    resolve_root,
    search_pattern_is_relative,
)
from .settings import (
    FILE_TOOLS,
    SettingsError,
    categorize,
    extract_target,
    friendly_name,
    load_settings,
    to_rule_set,
)


def mode_fallback(mode: Mode, category: Category) -> Decision:
    if category is Category.READ or mode is Mode.BYPASS:
        return Decision.ALLOW
    if mode is Mode.ACCEPT_EDITS and category is Category.WRITE:
        return Decision.ALLOW
    return Decision.ASK


@dataclass
class Engine:
    root: Path | None
    user: RuleSet
    project: RuleSet
    local: RuleSet
    local_path: Path
    start_mode: Mode
    policy_home: Path | None = None
    inherited: "Engine | None" = None
    checkout_local: bool = True

    def in_checkout(self, root: Path, *, local_enabled: bool = True) -> "Engine":
        root = root.resolve()
        local = root / ".zhisway" / "settings.local.yaml"
        local_enabled = local_enabled and local.resolve() == local
        return replace(
            new_engine(root, user_home=self.policy_home, read_local=local_enabled),
            inherited=self,
            checkout_local=local_enabled,
            start_mode=self.start_mode,
        )

    def _worktree_decision(
        self, friendly: str, target: str, mcp_server: str | None
    ) -> Decision | None:
        results = set()
        parent = self.inherited
        while parent is not None:
            for scope in (parent.local, parent.project, parent.user):
                results.add(scope.match(friendly, target, mcp_server=mcp_server))
            parent = parent.inherited
        for scope in (
            self.local if self.checkout_local else RuleSet(),
            RuleSet(deny=self.project.deny, ask=self.project.ask),
        ):
            results.add(scope.match(friendly, target, mcp_server=mcp_server))
        return next(
            (
                value
                for value in (Decision.DENY, Decision.ASK, Decision.ALLOW)
                if value in results
            ),
            None,
        )

    def refreshed(self) -> "Engine":
        if self.root is None or self.policy_home is None:
            return self
        return replace(
            self,
            user=to_rule_set(
                load_settings(self.policy_home / ".zhisway/settings.yaml"),
                self.policy_home / ".zhisway/settings.yaml",
            ),
            project=to_rule_set(
                load_settings(self.root / ".zhisway/settings.yaml"),
                self.root / ".zhisway/settings.yaml",
            ),
            local=to_rule_set(self.local_settings(), self.local_path)
            if self.checkout_local
            else RuleSet(),
            inherited=self.inherited.refreshed()
            if self.inherited is not None
            else None,
        )

    def check(
        self,
        mode: Mode,
        call: ToolCall,
        read_only: bool = False,
        *,
        mcp_server: str | None = None,
        allow_unmatched: bool = False,
    ) -> tuple[Decision, str]:
        target, is_file, valid = extract_target(call, mcp_server=mcp_server)
        category = categorize(call.name, read_only)
        if call.name == "bash" and target and hits_blacklist(target):
            return Decision.DENY, "命中危险命令黑名单"
        if is_file:
            if not valid:
                return Decision.DENY, "无法解析文件路径参数"
            resolved = project_target(self.root, target)
            if resolved is None:
                return Decision.DENY, "路径在项目目录之外或无法解析"
            target = resolved
            if category is Category.WRITE and is_protected_setting(self.root, target):
                return Decision.DENY, "项目配置需要由用户或永久授权更新"
            if call.name in ("glob", "grep"):
                key = "pattern" if call.name == "glob" else "glob"
                pattern = parse_arguments(call.input).get(key, "")
                if not isinstance(pattern, str) or not search_pattern_is_relative(
                    pattern
                ):
                    return Decision.DENY, "搜索模式必须留在项目目录内"
        elif not valid:
            return Decision.ASK, "未知工具或缺少可验证的命令"
        friendly = friendly_name(call.name)
        if self.inherited is not None:
            try:
                decision = self._worktree_decision(friendly, target, mcp_server)
            except TimeoutError:
                return Decision.DENY, "权限规则匹配超时"
            if decision is Decision.DENY:
                return decision, "匹配权限拒绝规则"
            if decision is Decision.ASK:
                return decision, "权限规则要求确认"
            if decision is Decision.ALLOW:
                return decision, ""
        for scope in (
            () if self.inherited is not None else (self.local, self.project, self.user)
        ):
            try:
                decision = scope.match(friendly, target, mcp_server=mcp_server)
            except TimeoutError:
                return Decision.DENY, "权限规则匹配超时"
            if decision is Decision.DENY:
                return decision, "匹配权限拒绝规则"
            if decision is Decision.ASK:
                return decision, "权限规则要求确认"
            if decision is Decision.ALLOW:
                return decision, ""
        decision = mode_fallback(mode, category)
        if allow_unmatched and mode is not Mode.PLAN and decision is Decision.ASK:
            return Decision.ALLOW, ""
        return (
            decision,
            f"{mode} 模式下需要确认{'文件写入' if category is Category.WRITE else '命令执行'}"
            if decision is Decision.ASK
            else "",
        )

    def bind_file_call(self, call: ToolCall) -> ToolCall | None:
        if call.name not in FILE_TOOLS:
            return call
        target, _, valid = extract_target(call)
        resolved = project_target(self.root, target) if valid else None
        is_write = categorize(call.name, read_only=False) is Category.WRITE
        if resolved is None or (is_write and is_protected_setting(self.root, resolved)):
            return None
        values = parse_arguments(call.input)
        values["path"] = resolved
        return ToolCall(call.id, call.name, json.dumps(values, ensure_ascii=False))

    def _allow_rule_target(
        self, call: ToolCall, *, mcp_server: str | None = None
    ) -> tuple[str, str, str]:
        if not self.checkout_local:
            raise SettingsError("当前工作树没有可用的本地权限文件")
        if (
            self.inherited is not None
            and self.check(Mode.BYPASS, call, mcp_server=mcp_server)[0]
            is not Decision.ALLOW
        ):
            raise SettingsError("已有规则拒绝永久授权")
        target, is_file, valid = extract_target(call, mcp_server=mcp_server)
        if not valid or self.root is None:
            raise SettingsError("此调用没有可保存的精确规则")
        if is_file:
            target = project_target(self.root, target)
            if target is None or is_protected_setting(self.root, target):
                raise SettingsError("无法保存越界或受保护路径")
        elif hits_blacklist(target):
            raise SettingsError("危险命令不能写入永久规则")
        if project_target(self.root, str(self.local_path)) is None:
            raise SettingsError("本地权限文件不在项目内")
        friendly = friendly_name(call.name)
        rule = (
            mcp_exact_rule(call.name, mcp_server)
            if mcp_server is not None and call.name.startswith("mcp__")
            else f"{friendly}({persistent_pattern(target)})"
        )

        return rule, friendly, target

    def allow_rule(self, call: ToolCall, *, mcp_server: str | None = None) -> str:
        return self._allow_rule_target(call, mcp_server=mcp_server)[0]

    def persist_local_allow(
        self, call: ToolCall, *, mcp_server: str | None = None
    ) -> None:
        rule, friendly, target = self._allow_rule_target(call, mcp_server=mcp_server)

        def check_local_settings(settings: dict) -> None:
            try:
                current = to_rule_set(settings, self.local_path).match(
                    friendly, target, mcp_server=mcp_server
                )
            except TimeoutError as error:
                raise SettingsError("权限规则匹配超时") from error
            if current in (Decision.DENY, Decision.ASK):
                raise SettingsError("本机规则优先拒绝或要求确认")

        self.local = to_rule_set(
            store_allow(self.local_path, rule, check_local_settings)
        )

    def local_settings(self) -> dict:
        if not self.checkout_local:
            raise SettingsError("当前工作树没有可用的本地权限文件")
        if self.root is None or project_target(self.root, str(self.local_path)) is None:
            raise SettingsError("本机权限文件需要位于项目内")
        if self.local_path.is_symlink() or (
            self.inherited is not None and self.local_path.resolve() != self.local_path
        ):
            raise SettingsError("本机权限文件需要为普通文件")
        return load_settings(self.local_path)

    def change_local_rules(self, expected: dict, effect: str | None, rule: str) -> None:
        self.local_settings()
        if effect is not None and (
            effect not in {"allow", "deny", "ask"}
            or not _valid_rule(expected, effect, rule)
        ):
            raise SettingsError("权限规则或效果无效")

        def change(data: dict) -> bool:
            if data != expected:
                raise SettingsError("本机权限配置已改变，请重新查看并确认")
            if effect is None:
                rules = data.get("permissions", {})
                for key in ("allow", "deny", "ask"):
                    rules.pop(key, None)
                if not rules:
                    data.pop("permissions", None)
                return data != expected
            rules = data.setdefault("permissions", {}).setdefault(effect, [])
            if not isinstance(rules, list):
                raise SettingsError(f"permissions.{effect} 必须是列表")
            if rule in rules:
                return False
            rules.append(rule)
            return True

        self.local = to_rule_set(update_settings(self.local_path, change))


def _valid_rule(settings: dict, effect: str, rule: str) -> bool:
    try:
        typed = settings.get("permissions", {}).get("match_syntax") == "typed"
        return parse_rule(rule, effect == "allow", typed=typed) is not None
    except ValueError:
        return False


def new_engine(
    root: Path, *, user_home: Path | None = None, read_local: bool = True
) -> Engine:
    local_path = root / ".zhisway/settings.local.yaml"
    try:
        resolved = resolve_root(root)
    except (OSError, RuntimeError, ValueError):
        return Engine(None, RuleSet(), RuleSet(), RuleSet(), local_path, Mode.DEFAULT)
    local_path = resolved / ".zhisway/settings.local.yaml"
    home = user_home if user_home is not None else Path.home()
    settings = []
    sources = (
        home / ".zhisway/settings.yaml",
        resolved / ".zhisway/settings.yaml",
        local_path,
    )
    for path in sources:
        try:
            settings.append(
                load_settings(path) if path != local_path or read_local else {}
            )
        except SettingsError:
            settings.append({})
    start = Mode.DEFAULT
    for entry in reversed(settings):
        value = entry.get("default_mode", entry.get("defaultMode"))
        if isinstance(value, str):
            start, valid = parse_mode(value)
            if valid:
                break
    user, project, local = (
        to_rule_set(entry, path) for entry, path in zip(settings, sources, strict=True)
    )
    return Engine(resolved, user, project, local, local_path, start, home)
