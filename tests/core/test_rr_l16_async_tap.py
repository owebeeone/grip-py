"""Regression tests for async tap fetch lifecycle (release readiness lane L16)."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any

from grip_core.core.async_tap import (
    AsyncRequestState,
    AsyncTapController,
    AsyncTapParams,
    create_async_tap,
)
from grip_core.core.grip import Grip, GripRegistry
from grip_core.core.grok import Grok


async def _until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached before timeout")
        await asyncio.sleep(0.005)


def _until_sync(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached before timeout")
        time.sleep(0.005)


def _build_param_tap_scenario() -> tuple[
    Grok, Any, Grip[Any], list[tuple[asyncio.AbstractEventLoop, int]], Any, Any
]:
    """Grok with an async tap whose fetch depends on a destination parameter."""
    from grip_core.core.atom_tap import create_atom_value_tap

    registry = GripRegistry()
    out = registry.add("Out", 0)
    param = registry.add("Param", 1)
    controller_grip = registry.add("Controller", value_type=object)
    grok = Grok(registry)

    ctx = grok.main_presentation_context.create_child()
    param_source = create_atom_value_tap(param, initial=1)
    ctx.register_tap(param_source)

    fetch_sites: list[tuple[asyncio.AbstractEventLoop, int]] = []

    async def fetcher(params: AsyncTapParams) -> dict[Grip[Any], Any]:
        fetch_sites.append((asyncio.get_running_loop(), threading.get_ident()))
        await asyncio.sleep(0.005)
        return {out: int(params.destination_params[param] or 0) * 10}

    tap = create_async_tap(
        provides=[out],
        destination_param_grips=[param],
        controller_grip=controller_grip,
        fetcher=fetcher,
    )
    grok.main_home_context.register_tap(tap)
    return grok, ctx, out, fetch_sites, param_source, controller_grip


def _assert_all_on_engine_loop(
    grok: Grok, fetch_sites: list[tuple[asyncio.AbstractEventLoop, int]]
) -> None:
    engine_loop = grok.get_async_loop()
    assert fetch_sites
    assert all(loop is engine_loop for loop, _ in fetch_sites)
    assert len({thread_id for _, thread_id in fetch_sites}) == 1


def test_async_tap_fetches_for_a_synchronous_caller() -> None:
    """GRIP-3 scenario A: no running loop in the caller."""
    grok, ctx, out, fetch_sites, param_source, controller_grip = _build_param_tap_scenario()
    drip = grok.query(out, ctx)

    _until_sync(lambda: drip.get() == 10)
    param_source.set(2)
    _until_sync(lambda: drip.get() == 20)

    controller = grok.query(controller_grip, ctx).get()
    assert controller is not None
    controller.refresh(force_refetch=True)
    _until_sync(lambda: len(fetch_sites) == 3)

    _assert_all_on_engine_loop(grok, fetch_sites)
    grok.close()


def test_async_tap_fetches_on_engine_loop_inside_asyncio_run() -> None:
    """GRIP-3 scenario B: first fetch and refetch share the engine loop."""

    async def scenario() -> None:
        grok, ctx, out, fetch_sites, param_source, _ = _build_param_tap_scenario()
        drip = grok.query(out, ctx)
        await _until(lambda: drip.get() == 10)
        param_source.set(3)
        await _until(lambda: drip.get() == 30)

        _assert_all_on_engine_loop(grok, fetch_sites)
        assert asyncio.get_running_loop() is not grok.get_async_loop()
        grok.close()

    asyncio.run(scenario())


def test_async_tap_fetches_for_a_foreign_thread_caller() -> None:
    """GRIP-3: a non-main thread without a loop (for example a Qt GUI thread)."""
    errors: list[BaseException] = []
    result: dict[str, Any] = {}

    def worker() -> None:
        try:
            grok, ctx, out, fetch_sites, param_source, _ = _build_param_tap_scenario()
            drip = grok.query(out, ctx)
            _until_sync(lambda: drip.get() == 10)
            param_source.set(4)
            _until_sync(lambda: drip.get() == 40)
            _assert_all_on_engine_loop(grok, fetch_sites)
            result["caller_thread"] = threading.get_ident()
            result["fetch_thread"] = fetch_sites[0][1]
            grok.close()
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(timeout=5.0)
    assert not thread.is_alive()
    if errors:
        raise errors[0]
    assert result["caller_thread"] != result["fetch_thread"]


def test_aborted_fetch_is_not_reported_as_success() -> None:
    """GRIP-6: a cancelled fetch must not run the success completion."""

    async def scenario() -> None:
        registry = GripRegistry()
        out = registry.add("Out", 0)
        state_grip = registry.add("State", value_type=object)
        controller_grip = registry.add("Controller", value_type=object)
        grok = Grok(registry)

        started = 0

        async def fetcher(_: AsyncTapParams) -> dict[Grip[Any], Any]:
            nonlocal started
            started += 1
            await asyncio.sleep(10)
            return {out: 99}

        tap = create_async_tap(
            provides=[out],
            state_grip=state_grip,
            controller_grip=controller_grip,
            fetcher=fetcher,
        )
        grok.main_home_context.register_tap(tap)
        ctx = grok.main_presentation_context.create_child()
        drip = grok.query(out, ctx)
        controller_drip = grok.query(controller_grip, ctx)

        await _until(lambda: started == 1 and controller_drip.get() is not None)
        controller: AsyncTapController = controller_drip.get()
        controller.abort()
        await asyncio.sleep(0.05)

        request_state: AsyncRequestState = tap.get_request_state(ctx)
        assert request_state.state.type != "success"
        assert request_state.state.retrieved_at is None
        assert drip.get() == 0
        assert started == 1
        grok.close()

    asyncio.run(scenario())


def test_retry_during_fetch_starts_a_new_fetch() -> None:
    """GRIP-6: retry() must not join the in-flight task it just cancelled."""

    async def scenario() -> None:
        registry = GripRegistry()
        out = registry.add("Out", 0)
        controller_grip = registry.add("Controller", value_type=object)
        grok = Grok(registry)

        started = 0

        async def fetcher(_: AsyncTapParams) -> dict[Grip[Any], Any]:
            nonlocal started
            started += 1
            if started == 1:
                await asyncio.sleep(10)
                return {out: 1}
            await asyncio.sleep(0.01)
            return {out: 42}

        tap = create_async_tap(
            provides=[out],
            controller_grip=controller_grip,
            fetcher=fetcher,
        )
        grok.main_home_context.register_tap(tap)
        ctx = grok.main_presentation_context.create_child()
        drip = grok.query(out, ctx)
        controller_drip = grok.query(controller_grip, ctx)

        await _until(lambda: started == 1 and controller_drip.get() is not None)
        controller_drip.get().retry()

        await _until(lambda: drip.get() == 42)
        assert started == 2
        assert tap.get_request_state(ctx).state.type == "success"
        grok.close()

    asyncio.run(scenario())
