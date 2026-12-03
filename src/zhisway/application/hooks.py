import asyncio

from ..agent.runtime import SessionRuntime
from ..hooks.engine import HookEngine, HookScope
from ..hooks.events import Event
from ..permission import Mode


async def check_submission(
    hooks: HookEngine | None,
    runtime: SessionRuntime,
    mode: Mode,
    text: str,
    cancel: asyncio.Event,
) -> tuple[str | None, tuple[tuple[int, str], ...]]:
    if hooks is None or cancel.is_set():
        return None, ()
    state = runtime.hook_state
    scope = HookScope()
    pending = asyncio.create_task(
        hooks.dispatch(
            Event.USER_PROMPT_SUBMIT,
            state,
            scope,
            runtime.session.session_id,
            str(mode),
            prompt=text,
        )
    )
    stopping = asyncio.create_task(cancel.wait())
    try:
        await asyncio.wait((pending, stopping), return_when=asyncio.FIRST_COMPLETED)
        return (
            (None, ()) if cancel.is_set() else (pending.result(), tuple(scope.pending))
        )
    finally:
        for task in (pending, stopping):
            if not task.done():
                task.cancel()
        await asyncio.gather(pending, stopping, return_exceptions=True)
        if cancel.is_set():
            await state.cancel_tasks(scope=scope)
        scope.close()


async def dispatch_session_hook(hooks, event, runtime, mode) -> None:
    if hooks is not None:
        state = runtime.hook_state
        await hooks.dispatch(
            event, state, state.waiting, runtime.session.session_id, str(mode)
        )


async def close_session_hooks(hooks, runtime, mode) -> bool:
    state = runtime.hook_state
    if hooks is None or state.session_ended:
        return True
    state.session_ended = True
    await state.cancel_tasks()
    state.waiting.close()
    try:
        async with asyncio.timeout(5):
            await dispatch_session_hook(hooks, Event.SESSION_END, runtime, mode)
            await asyncio.gather(*state.jobs, return_exceptions=True)
        return True
    except TimeoutError:
        return False
    finally:
        await state.cancel_tasks()
