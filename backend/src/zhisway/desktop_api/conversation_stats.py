from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from time import perf_counter_ns

from ..agent.event import ModelCallTiming
from ..llm import Provider, Request, StreamEvent, Usage
from ..session import LoadedSession
from ..session.usage_metrics import SessionUsageMetrics


def conversation_stats(loaded: LoadedSession | None) -> dict:
    if loaded is None:
        return SessionUsageMetrics().snapshot()
    metrics = loaded.usage_metrics
    return metrics.snapshot(
        loaded.usage if metrics.usage_calls else None, len(loaded.successful_turns)
    )


class CompactUsageProvider:
    """Observe usage from context summaries, which are consumed outside the chat stream."""

    def __init__(
        self,
        provider: Provider,
        on_usage: Callable[[Usage, ModelCallTiming], Awaitable[None]],
    ) -> None:
        self._provider = provider
        self._on_usage = on_usage

    @property
    def name(self) -> str:
        return self._provider.name

    @property
    def model(self) -> str:
        return self._provider.model

    async def stream(self, request: Request) -> AsyncGenerator[StreamEvent, None]:
        started_ns = perf_counter_ns()
        usage = None
        async with aclosing(self._provider.stream(request)) as events:
            async for event in events:
                if event.usage is not None:
                    usage = event.usage
                if event.done and event.err is None and usage is not None:
                    await self._on_usage(
                        usage, ModelCallTiming(perf_counter_ns() - started_ns)
                    )
                    usage = None
                yield event

    async def aclose(self) -> None:
        await self._provider.aclose()
