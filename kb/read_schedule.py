"""Limit concurrent manifest lookups without occupying the request worker pool."""

from __future__ import annotations

import asyncio
import os
from contextvars import ContextVar

from starlette.concurrency import run_in_threadpool

_handoff = ContextVar("kb_read_handoff", default=None)


def make_gate():
    count = int(os.environ.get("KB_LOCAL_READ_SLOTS", "2"))
    if not 0 <= count <= 32:
        raise ValueError("KB_LOCAL_READ_SLOTS must be between 0 and 32")
    return asyncio.BoundedSemaphore(count) if count else None


def before_model_wait():
    """Return the local slot before waiting on a provider or a shared in-flight call."""
    callback = _handoff.get()
    if callback is not None:
        _handoff.set(None)
        callback()


async def dispatch(req, store, operation, *args, scheduled=True):
    """Admit a validated request before opening a connection or taking a snapshot."""
    user = req.state.identity

    def execute():
        with store.connect() as db:
            if scheduled:
                user.recheck(db)
            return operation(store, db, user, *args)

    gate = req.app.state.read_gate if scheduled else None
    if gate is None:
        return await run_in_threadpool(execute)

    loop = asyncio.get_running_loop()
    released = False

    def release():
        # Both the worker handoff and normal/error completion run on this loop.
        nonlocal released
        if not released:
            released = True
            gate.release()

    def completed(task):
        release()
        # 请求可能已经取消，仍须接收后台异常，避免事件循环记录查询内容。
        if not task.cancelled():
            task.exception()

    await gate.acquire()
    token = _handoff.set(lambda: loop.call_soon_threadsafe(release))
    try:
        work = asyncio.create_task(run_in_threadpool(execute))
    except BaseException:
        release()
        raise
    finally:
        _handoff.reset(token)
    # 取消等待者不会停止已运行的同步读取，名额随线程完成或模型交接释放。
    work.add_done_callback(completed)
    return await asyncio.shield(work)
