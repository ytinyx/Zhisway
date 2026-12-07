from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from ..config import ProviderConfig
from .call_log import ModelCallLog, RequestPurpose
from .call_log import mask_credentials as mask_credentials
from .reasoning import ReasoningReplay

ROLE_TOOL = "tool"


@dataclass
class ToolDefinition:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class ToolCall:
    id: str
    name: str
    input: str


def has_valid_tool_call_identities(calls: list[ToolCall]) -> bool:
    return all(
        isinstance(call.id, str)
        and call.id.strip()
        and isinstance(call.name, str)
        and call.name.strip()
        for call in calls
    ) and len({call.id for call in calls}) == len(calls)


def malformed_tool_batch(
    calls: list[ToolCall], finish_reason: str | None, *, complete: bool
) -> bool:
    if calls:
        return not complete or not has_valid_tool_call_identities(calls)
    return finish_reason in ("tool_calls", "tool_use")


@dataclass
class ToolResult:
    tool_call_id: str
    content: str
    is_error: bool = False


@dataclass
class Message:
    role: Literal["user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    reasoning_replay: ReasoningReplay | None = field(
        default=None, repr=False, kw_only=True
    )


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write: int = 0
    cache_read: int = 0
    input_includes_cache: bool = field(default=False, repr=False, compare=False)
    cache_read_reported: bool = field(
        default=False, repr=False, compare=False, kw_only=True
    )


@dataclass(frozen=True)
class System:
    stable: str = ""
    environment: str = ""


@dataclass
class Request:
    messages: list[Message] = field(default_factory=list)
    tools: list[ToolDefinition] = field(default_factory=list)
    system: System = field(default_factory=System)
    reminder: str = ""
    purpose: RequestPurpose = "chat"
    max_output_tokens: int | None = None
    on_dispatch: Callable[[], None] | None = field(
        default=None, repr=False, compare=False
    )

    include_public_reasoning: bool = False

    @property
    def is_tool_continuation(self) -> bool:
        if self.purpose not in ("chat", "skill_fork", "subagent") or not self.messages:
            return False
        last = self.messages[-1]
        return last.role == ROLE_TOOL and bool(last.tool_results)

    def mark_dispatched(self) -> None:
        callback = self.on_dispatch
        self.on_dispatch = None
        if callback is not None:
            callback()


@dataclass
class StreamEvent:
    public_reasoning: str = field(default="", repr=False, kw_only=True)
    text: str = ""
    done: bool = False
    err: Exception | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    tool_batch_complete: bool | None = None
    usage: Usage | None = None
    reasoning_replay: ReasoningReplay | None = field(default=None, repr=False)


class Provider(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def model(self) -> str: ...

    def stream(self, request: Request) -> AsyncGenerator[StreamEvent, None]: ...

    async def aclose(self) -> None: ...


_ERROR_MESSAGES = {
    "auth": "模型鉴权失败，请检查所选配置的密钥。",
    "rate_limit": "模型请求受到限流，请稍后再试。",
    "model_or_endpoint": "模型或端点不可用，请检查模型名与请求地址。",
    "network": "模型连接中断或超时，请检查网络后再试。",
    "protocol": "模型工具响应格式不完整，请重试。",
    "prompt_too_long": "模型上下文超过当前窗口。",
    "request": "模型请求失败，请检查配置或稍后再试。",
    "reasoning_history": "当前会话的工具历史无法用于所选模型的推理模式，请关闭推理或新建会话。",
    "reasoning_effort": "所选模型不支持当前推理设置，请检查配置。",
}
_STATUS_KINDS = {401: "auth", 403: "auth", 404: "model_or_endpoint", 429: "rate_limit"}


class ProviderError(Exception):
    def __init__(self, kind: str) -> None:
        self.kind = kind
        super().__init__(_ERROR_MESSAGES.get(kind, _ERROR_MESSAGES["request"]))


class PromptTooLongError(ProviderError):
    def __init__(self) -> None:
        super().__init__("prompt_too_long")


def _is_context_limit(status_code: int | None, body: object) -> bool:
    if status_code not in (400, 413):
        return False
    details = body.get("error", body) if isinstance(body, dict) else body
    if isinstance(details, dict):
        codes = (
            "prompt_too_long",
            "context_length_exceeded",
            "context_window_exceeded",
        )
        if details.get("code") in codes or details.get("type") in codes:
            return True
        details = details.get("message")
    if not isinstance(details, str):
        return False
    message = details.casefold()
    return any(
        phrase in message
        for phrase in (
            "prompt is too long",
            "prompt too long",
            "maximum context length",
            "context length exceeded",
            "context window exceeded",
        )
    )


def make_provider_error(
    status_code: int | None, *, network: bool = False, body: object = None
) -> ProviderError:
    if _is_context_limit(status_code, body):
        return PromptTooLongError()
    kind = "network" if network else _STATUS_KINDS.get(status_code, "request")
    return ProviderError(kind)


def new_provider(
    cfg: ProviderConfig, *, call_log: ModelCallLog | None = None
) -> Provider:
    if cfg.protocol == "anthropic":
        from .anthropic_provider import AnthropicProvider

        return AnthropicProvider(cfg, call_log=call_log)
    if cfg.protocol == "openai":
        from .openai_provider import OpenAIProvider

        return OpenAIProvider(cfg, call_log=call_log)
    raise ValueError("未知的模型协议")
