import asyncio
from collections.abc import Coroutine
from typing import Any


class InProcess:
    def __init__(self) -> None:
        self.jobs: dict[str, asyncio.Task[None]] = {}

    def start(self, member: str, job: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(job)
        self.jobs[member] = task

    def running(self) -> int:
        return sum(not task.done() for task in self.jobs.values())

    async def stop(self, ids: set[str]) -> None:
        active = [
            job for member, job in self.jobs.items() if member in ids and not job.done()
        ]
        for job in active:
            job.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
