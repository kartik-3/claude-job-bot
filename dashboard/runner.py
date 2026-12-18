"""Single-flight background runner for pipeline commands.

One task runs at a time (matches the "no parallelism" rule for applying and
avoids SQLite write contention). Tasks run in a plain thread, because the
Playwright sync API can't run inside an asyncio event loop.
"""

import logging
import threading
import traceback
import uuid
from collections import deque
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from pipeline import PipelineError

logger = logging.getLogger(__name__)

MAX_LOG_LINES = 2000
MAX_HISTORY = 20

TaskStatus = Literal["running", "succeeded", "failed", "cancelled"]


class TaskBusyError(Exception):
    """A task is already running."""


class Task(BaseModel):
    id: str
    command: str
    params: dict[str, Any] = Field(default_factory=dict)
    status: TaskStatus = "running"
    cancel_requested: bool = False
    started_at: str
    finished_at: str | None = None
    result: dict[str, Any] | None = None
    summary: str | None = None
    error: str | None = None
    log_count: int = 0  # total lines ever logged; `since` offsets are in these units


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class _TaskLogHandler(logging.Handler):
    """Collects log records emitted by one task's thread into a bounded buffer."""

    def __init__(self, thread_ident: int, sink: Callable[[str], None]) -> None:
        super().__init__(level=logging.INFO)
        self._ident = thread_ident
        self._sink = sink
        self.setFormatter(logging.Formatter("%(levelname)s %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread != self._ident:
            return
        try:
            self._sink(self.format(record))
        except Exception:  # never let log capture break a task
            self.handleError(record)


class TaskRunner:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, Task] = {}
        self._order: deque[str] = deque()
        self._logs: dict[str, list[str]] = {}
        self._log_offsets: dict[str, int] = {}  # lines dropped from the front
        self._cancel: dict[str, threading.Event] = {}
        self._active: str | None = None

    # -- public API ---------------------------------------------------------

    def start(
        self,
        command: str,
        params: dict[str, Any],
        fn: Callable[[Callable[[], bool]], Any],
    ) -> Task:
        """Start ``fn(should_stop)`` in a thread. Raises TaskBusyError if one is running.

        ``fn`` returns a pydantic model with ``summary()``, or any dict-like result.
        """
        with self._lock:
            if self._active is not None:
                raise TaskBusyError(self._tasks[self._active].command)
            task = Task(id=uuid.uuid4().hex[:12], command=command, params=params, started_at=_now())
            self._tasks[task.id] = task
            self._order.append(task.id)
            self._logs[task.id] = []
            self._log_offsets[task.id] = 0
            self._cancel[task.id] = threading.Event()
            self._active = task.id
            self._trim_history()

        thread = threading.Thread(
            target=self._run, args=(task.id, fn), name=f"task-{task.id}", daemon=True
        )
        thread.start()
        return task.model_copy()

    def cancel(self, task_id: str) -> Task | None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            if task.status == "running":
                task.cancel_requested = True
                self._cancel[task_id].set()
            return task.model_copy()

    def get(self, task_id: str, since: int = 0) -> tuple[Task, list[str]] | None:
        """Return the task and its log lines after absolute index ``since``."""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            offset = self._log_offsets[task_id]
            lines = self._logs[task_id][max(0, since - offset):]
            return task.model_copy(), list(lines)

    def list(self) -> list[Task]:
        with self._lock:
            return [self._tasks[i].model_copy() for i in reversed(self._order)]

    def is_busy(self) -> bool:
        with self._lock:
            return self._active is not None

    # -- internals ----------------------------------------------------------

    def _trim_history(self) -> None:
        while len(self._order) > MAX_HISTORY:
            oldest = self._order[0]
            if oldest == self._active:
                break
            self._order.popleft()
            for store in (self._tasks, self._logs, self._log_offsets, self._cancel):
                store.pop(oldest, None)

    def _append_log(self, task_id: str, line: str) -> None:
        with self._lock:
            logs = self._logs.get(task_id)
            if logs is None:
                return
            logs.append(line)
            if len(logs) > MAX_LOG_LINES:
                drop = len(logs) - MAX_LOG_LINES
                del logs[:drop]
                self._log_offsets[task_id] += drop
            self._tasks[task_id].log_count += 1

    def _run(self, task_id: str, fn: Callable[[Callable[[], bool]], Any]) -> None:
        handler = _TaskLogHandler(
            threading.get_ident(), lambda line: self._append_log(task_id, line)
        )
        root = logging.getLogger()
        previous_level = root.level
        root.addHandler(handler)
        if previous_level > logging.INFO or previous_level == logging.NOTSET:
            root.setLevel(logging.INFO)

        cancel_event = self._cancel[task_id]
        result: Any = None
        error: str | None = None
        try:
            result = fn(cancel_event.is_set)
        except PipelineError as exc:
            error = str(exc)
            logger.error("Task %s failed: %s", task_id, exc)
        except BaseException as exc:  # incl. SystemExit from library code
            # Log the traceback for debugging; the user-facing error stays short.
            # Never include resume/answer content in messages here.
            error = f"{type(exc).__name__}: {exc}"
            logger.error("Task %s crashed: %s\n%s", task_id, error, traceback.format_exc())
        finally:
            root.removeHandler(handler)
            root.setLevel(previous_level)

        with self._lock:
            task = self._tasks[task_id]
            task.finished_at = _now()
            if error is not None:
                task.status = "failed"
                task.error = error
            else:
                if hasattr(result, "model_dump"):
                    task.result = result.model_dump()
                elif isinstance(result, dict):
                    task.result = result
                if hasattr(result, "summary"):
                    task.summary = result.summary()
                task.status = "cancelled" if cancel_event.is_set() else "succeeded"
            self._active = None


runner = TaskRunner()
