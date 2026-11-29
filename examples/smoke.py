"""Check model cache usage or run an offline permission write smoke test."""

import argparse
import asyncio
from collections.abc import AsyncGenerator
from pathlib import Path
from tempfile import TemporaryDirectory

from zhisway import __version__
from zhisway.agent import Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.compact.state import SessionContext
from zhisway.config import effective_context_window, load
from zhisway.conversation import Conversation
from zhisway.llm import Request, StreamEvent, ToolCall, new_provider
from zhisway.permission import Mode, Outcome
from zhisway.permission.engine import new_engine
from zhisway.tool import new_default_registry


class _PermissionSmokeProvider:
    name = "offline"
    model = "permission-smoke"

    async def stream(self, request: Request) -> AsyncGenerator[StreamEvent, None]:
        if request.messages[-1].role == "tool":
            yield StreamEvent(text="写入完成", done=True)
            return
        yield StreamEvent(
            tool_calls=[
                ToolCall(
                    "permission-write",
                    "write_file",
                    '{"path":"summary.txt","content":"青禾"}',
                )
            ],
            finish_reason="tool_calls",
            done=True,
        )

    async def aclose(self) -> None:
        pass


async def permission_write_smoke() -> None:
    with TemporaryDirectory(prefix="zhisway-permission-") as directory:
        work_dir = Path(directory)
        policy = new_engine(work_dir, user_home=work_dir / "home")
        history = Conversation()
        agent = Agent(
            _PermissionSmokeProvider(),
            new_default_registry(work_dir),
            permission_engine=policy,
        )
        async for event in agent.run(history, "写入青禾摘要", mode=Mode.BYPASS):
            if event.approval is not None:
                raise SystemExit("bypassPermissions unexpectedly requested approval")
            if event.err is not None:
                raise SystemExit(str(event.err))

        messages = history.messages()
        if len(messages) != 4 or not messages[2].tool_results:
            raise SystemExit("permission smoke write result was missing")
        (result,) = messages[2].tool_results
        if result.tool_call_id != "permission-write" or result.is_error:
            raise SystemExit("permission smoke write result was incorrect")
        if (work_dir / "summary.txt").read_text(encoding="utf-8") != "青禾":
            raise SystemExit("permission smoke file did not contain the expected text")
        if policy.local_path.exists():
            raise SystemExit("permission smoke unexpectedly saved a permanent rule")
    print("permission write smoke passed (bypassPermissions)")


async def smoke(provider_index: int) -> None:
    work_dir = Path.cwd()
    config = load(work_dir / ".zhisway/config.yaml")
    selected = config.providers[provider_index]
    provider = new_provider(selected)
    registry = new_default_registry(work_dir)
    history = Conversation()
    try:
        agent = Agent(
            provider,
            registry,
            __version__,
            secrets=(selected.api_key,),
            permission_engine=new_engine(work_dir),
            runtime=SessionRuntime(
                SessionContext.create(work_dir), effective_context_window(selected)
            ),
        )
        for question in (
            "请直接用一句话回答青禾的颜色含义。",
            "请用一句话概括上一条。",
        ):
            async for event in agent.run(history, question):
                if event.approval:
                    event.approval.respond.set_result(Outcome.DENY_ONCE)
                if event.usage:
                    usage = event.usage
                    print(
                        f"input={usage.input_tokens} output={usage.output_tokens} "
                        f"cache_write={usage.cache_write} cache_read={usage.cache_read}"
                    )
                if event.err:
                    raise SystemExit(str(event.err))
    finally:
        await provider.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--provider", type=int, default=0, help="YAML 模型索引，从 0 起"
    )
    parser.add_argument(
        "--permission-write", action="store_true", help="使用离线模型执行权限写入验收"
    )
    args = parser.parse_args()
    if args.permission_write:
        asyncio.run(permission_write_smoke())
    else:
        asyncio.run(smoke(args.provider))


if __name__ == "__main__":
    main()
