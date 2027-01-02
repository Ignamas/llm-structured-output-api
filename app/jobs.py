from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("jobs")

JOB_TTL_SECONDS = 900
MAX_JOBS = 50


@dataclass
class Job:
    id: str
    request_id: str
    created: float = field(default_factory=time.monotonic)
    finished: float | None = None
    status_code: int | None = None
    result: dict[str, Any] | None = None

    def view(self) -> dict[str, Any]:
        end = self.finished or time.monotonic()
        body: dict[str, Any] = {
            "job_id": self.id,
            "request_id": self.request_id,
            "status": "running" if self.finished is None else "done",
            "elapsed_seconds": int(end - self.created),
        }
        if self.finished is not None:
            body["status_code"] = self.status_code
            body["result"] = self.result
        return body


class JobStore:
    """Ejecuta briefs en segundo plano para que un proxy no corte pedidos largos."""

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._tasks: set[asyncio.Task] = set()

    def _prune(self, limit: int = MAX_JOBS) -> None:
        now = time.monotonic()
        done = [job for job in self._jobs.values() if job.finished is not None]
        for job in done:
            if now - job.finished > JOB_TTL_SECONDS or len(self._jobs) > limit:
                del self._jobs[job.id]

    def start(
        self,
        request_id: str,
        work: Callable[[], Awaitable[tuple[int, dict[str, Any]]]],
        on_finish: Callable[[], None],
    ) -> Job:
        self._prune(MAX_JOBS - 1)
        job = Job(id=uuid.uuid4().hex, request_id=request_id)
        self._jobs[job.id] = job

        async def run() -> None:
            try:
                job.status_code, job.result = await work()
            except Exception:
                logger.exception("job failed")
                job.status_code = 500
                job.result = {
                    "error": "internal_error",
                    "message": "Error interno al procesar el brief.",
                    "request_id": request_id,
                }
            finally:
                job.finished = time.monotonic()
                on_finish()

        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job

    def get(self, job_id: str) -> Job | None:
        self._prune()
        return self._jobs.get(job_id)

    async def shutdown(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
