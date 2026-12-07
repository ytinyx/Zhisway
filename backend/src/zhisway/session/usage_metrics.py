from dataclasses import dataclass

from ..llm import Usage

_NS_PER_SECOND = 1_000_000_000


def _count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("无效的会话统计")
    return value


def _optional_count(value: object) -> int | None:
    return None if value is None else _count(value)


@dataclass(frozen=True)
class ModelUsageSnapshot:
    model: str
    context_window: int
    elapsed_ns: int
    first_token_ns: int | None
    input_tokens: int | None
    output_tokens: int | None

    @classmethod
    def decode(cls, data: dict):
        model = data["model"]
        if not isinstance(model, str) or not model:
            raise ValueError("无效的统计模型名称")
        model.encode("utf-8")
        return cls(
            model,
            _count(data["context_window"]),
            _count(data["elapsed_ns"]),
            _optional_count(data.get("first_token_ns")),
            _optional_count(data.get("input_tokens")),
            _optional_count(data.get("output_tokens")),
        )


@dataclass
class TurnUsageMetrics:
    """Measurements for one foreground run, in addition to the token usage rows."""

    turn_id: str
    last_call: ModelUsageSnapshot | None = None
    model_ns: int | None = None
    tool_ns: int | None = None
    calls_without_usage: int = 0
    cache_input_tokens: int = 0
    cached_input_tokens: int | None = None

    def add_call(self, call: ModelUsageSnapshot, cache_read: int | None) -> None:
        self.last_call = call
        self.model_ns = (self.model_ns or 0) + call.elapsed_ns
        if call.input_tokens is None:
            self.calls_without_usage += 1
        elif cache_read is not None and 0 <= cache_read <= call.input_tokens:
            self.cache_input_tokens += call.input_tokens
            self.cached_input_tokens = (self.cached_input_tokens or 0) + cache_read

    def add_tool(self, elapsed_ns: int) -> None:
        self.tool_ns = (self.tool_ns or 0) + elapsed_ns

    @classmethod
    def decode(cls, data: dict):
        turn_id = data["turn_id"]
        last_call = data.get("last_call")
        if not isinstance(turn_id, str) or not turn_id:
            raise ValueError("无效的统计回合标识")
        turn_id.encode("utf-8")
        return cls(
            turn_id=turn_id,
            last_call=ModelUsageSnapshot.decode(last_call)
            if last_call is not None
            else None,
            model_ns=_optional_count(data.get("model_ns")),
            tool_ns=_optional_count(data.get("tool_ns")),
            calls_without_usage=_count(data["calls_without_usage"]),
            cache_input_tokens=_count(data["cache_input_tokens"]),
            cached_input_tokens=_optional_count(data.get("cached_input_tokens")),
        )


@dataclass
class SessionUsageMetrics:
    model_ns: int | None = None
    tool_ns: int | None = None
    calls_without_usage: int = 0
    cache_input_tokens: int = 0
    cached_input_tokens: int | None = None
    usage_calls: int = 0
    last_request_model: str | None = None
    latest_reply: ModelUsageSnapshot | None = None
    first_token_total_ns: int = 0
    first_token_samples: int = 0

    def add_turn(self, metrics: TurnUsageMetrics) -> None:
        if metrics.model_ns is not None:
            self.model_ns = (self.model_ns or 0) + metrics.model_ns
        if metrics.tool_ns is not None:
            self.tool_ns = (self.tool_ns or 0) + metrics.tool_ns
        if metrics.cached_input_tokens is not None:
            self.cached_input_tokens = (
                self.cached_input_tokens or 0
            ) + metrics.cached_input_tokens
            self.cache_input_tokens += metrics.cache_input_tokens
        self.calls_without_usage += metrics.calls_without_usage
        if metrics.last_call is not None:
            self.last_request_model = metrics.last_call.model

    def add_reply(self, call: ModelUsageSnapshot | None) -> None:
        self.latest_reply = call
        if call is not None and call.first_token_ns is not None:
            self.first_token_total_ns += call.first_token_ns
            self.first_token_samples += 1

    def snapshot(self, usage: Usage | None = None, completed_turns: int = 0) -> dict:
        latest = self.latest_reply
        cache = self.cached_input_tokens
        reply_input = latest.input_tokens if latest is not None else None
        reply_window = latest.context_window if latest is not None else None
        speed = (
            latest.output_tokens * _NS_PER_SECOND / latest.elapsed_ns
            if latest is not None
            and latest.output_tokens is not None
            and latest.elapsed_ns
            else None
        )
        return {
            "completed_turns": completed_turns,
            "recorded_calls": self.usage_calls + self.calls_without_usage or None,
            "total_tokens": usage.input_tokens + usage.output_tokens
            if usage is not None
            else None,
            "input_tokens": usage.input_tokens if usage is not None else None,
            "output_tokens": usage.output_tokens if usage is not None else None,
            "cached_input_tokens": cache,
            "uncached_input_tokens": self.cache_input_tokens - cache
            if cache is not None
            else None,
            "cache_hit_rate": cache / self.cache_input_tokens
            if cache is not None and self.cache_input_tokens
            else None,
            "model_seconds": self.model_ns / _NS_PER_SECOND
            if self.model_ns is not None
            else None,
            "tool_seconds": self.tool_ns / _NS_PER_SECOND
            if self.tool_ns is not None
            else None,
            "average_first_token_seconds": (
                self.first_token_total_ns / (_NS_PER_SECOND * self.first_token_samples)
                if self.first_token_samples
                else None
            ),
            "latest_reply_tokens_per_second": speed,
            "latest_reply_input_tokens": reply_input,
            "latest_reply_context_window_tokens": reply_window,
            "latest_reply_context_usage_rate": (
                reply_input / reply_window
                if reply_input is not None and reply_window
                else None
            ),
            "last_request_model": self.last_request_model,
        }
