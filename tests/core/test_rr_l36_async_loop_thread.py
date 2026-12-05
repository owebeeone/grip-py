"""REL-9: the engine loop thread carries the distribution's name, as documented."""

from __future__ import annotations

import asyncio
import threading

from grip_core.core.async_loop import get_shared_async_loop


def test_shared_async_loop_thread_is_named_for_grip_core() -> None:
    loop = get_shared_async_loop()

    async def thread_name() -> str:
        return threading.current_thread().name

    name = asyncio.run_coroutine_threadsafe(thread_name(), loop).result(timeout=1)
    assert name == "grip-core-async-loop"
