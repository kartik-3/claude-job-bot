"""Tests for the single-flight task runner."""
import logging
import threading
import time

import pytest
from pydantic import BaseModel

from dashboard.runner import TaskBusyError, TaskRunner
from pipeline import PipelineError


class _Result(BaseModel):
    n: int

    def summary(self) -> str:
        return f"did {self.n}"


def _wait_done(runner: TaskRunner, task_id: str, timeout: float = 5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        task, lines = runner.get(task_id)
        if task.status != "running":
            return task, lines
        time.sleep(0.01)
    raise AssertionError("task did not finish")


def test_success_records_result_and_logs():
    runner = TaskRunner()

    def fn(stop):
        logging.getLogger("x").info("hello")
        return _Result(n=3)

    task = runner.start("discover", {}, fn)
    done, lines = _wait_done(runner, task.id)
    assert done.status == "succeeded"
    assert done.summary == "did 3"
    assert done.result == {"n": 3}
    assert any("hello" in line for line in lines)
    assert not runner.is_busy()


def test_second_start_while_running_raises_busy():
    runner = TaskRunner()
    gate = threading.Event()
    first = runner.start("discover", {}, lambda stop: gate.wait(5) and _Result(n=1))
    with pytest.raises(TaskBusyError):
        runner.start("evaluate", {}, lambda stop: _Result(n=2))
    gate.set()
    _wait_done(runner, first.id)
    # Runner is free again afterwards.
    again = runner.start("evaluate", {}, lambda stop: _Result(n=2))
    assert _wait_done(runner, again.id)[0].status == "succeeded"


def test_exception_becomes_failed_without_crashing():
    runner = TaskRunner()

    def boom(stop):
        raise RuntimeError("kaput")

    task = runner.start("apply", {}, boom)
    done, lines = _wait_done(runner, task.id)
    assert done.status == "failed"
    assert "kaput" in done.error
    assert any("crashed" in line for line in lines)
    assert not runner.is_busy()


def test_system_exit_is_caught():
    runner = TaskRunner()

    def exits(stop):
        raise SystemExit(1)

    task = runner.start("tailor", {}, exits)
    assert _wait_done(runner, task.id)[0].status == "failed"


def test_pipeline_error_message_is_shown_verbatim():
    runner = TaskRunner()

    def fn(stop):
        raise PipelineError("Missing profile/resume.md")

    task = runner.start("evaluate", {}, fn)
    done, _ = _wait_done(runner, task.id)
    assert done.status == "failed"
    assert done.error == "Missing profile/resume.md"


def test_cancel_sets_flag_and_marks_cancelled():
    runner = TaskRunner()
    started = threading.Event()

    def loop(stop):
        started.set()
        while not stop():
            time.sleep(0.01)
        return _Result(n=0)

    task = runner.start("discover", {}, loop)
    assert started.wait(5)
    assert runner.cancel(task.id).cancel_requested is True
    assert _wait_done(runner, task.id)[0].status == "cancelled"


def test_log_since_offset_returns_only_new_lines():
    runner = TaskRunner()

    def fn(stop):
        log = logging.getLogger("y")
        log.info("one")
        log.info("two")
        return _Result(n=0)

    task = runner.start("discover", {}, fn)
    _, lines = _wait_done(runner, task.id)
    assert len(lines) == 2
    _, tail = runner.get(task.id, since=1)
    assert len(tail) == 1 and "two" in tail[0]


def test_other_threads_logs_are_not_captured():
    runner = TaskRunner()
    release = threading.Event()

    def fn(stop):
        release.wait(5)
        return _Result(n=0)

    task = runner.start("discover", {}, fn)
    logging.getLogger("z").warning("from main thread")
    release.set()
    _, lines = _wait_done(runner, task.id)
    assert not any("from main thread" in line for line in lines)
