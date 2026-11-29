"""Run two short prompts and report observed cache and token counts."""

import argparse
import asyncio
from pathlib import Path

from zhisway import __version__
from zhisway.agent import Agent
from zhisway.agent.runtime import SessionRuntime
from zhisway.compact.state import SessionContext
from zhisway.config import effective_context_window, load
from zhisway.conversation import Conversation
from zhisway.llm import new_provider
from zhisway.permission import Outcome
from zhisway.permission.engine import new_engine
from zhisway.tool import new_default_registry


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
    args = parser.parse_args()
    asyncio.run(smoke(args.provider))


if __name__ == "__main__":
    main()
