"""Taps must not keep read-only destination contexts alive (GRIP-10).

A consumer that only calls ``query(...).get()`` never unsubscribes, so the tap
gets no disconnect. The tap must hold such a context weakly and release its
state for it once the context is collected.
"""

from __future__ import annotations

import asyncio
import gc
import time
import weakref
from collections.abc import AsyncIterator, Callable
from typing import Any

from grip_core.core.async_stream_tap import AsyncStreamTapParams, create_async_stream_multi_tap
from grip_core.core.async_tap import AsyncTapParams, create_async_tap
from grip_core.core.atom_tap import create_atom_value_tap
from grip_core.core.grip import Grip, GripRegistry
from grip_core.core.grok import Grok

CHILDREN = 20


def _until_sync(
    predicate: Callable[[], bool], timeout: float = 2.0, *, collect: bool = True
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached before timeout")
        if collect:
            gc.collect()
        time.sleep(0.01)


def _get_only_children(
    grok: Grok, out: Grip[Any], param: Grip[Any] | None, expected: Callable[[int], Any]
) -> list[weakref.ref]:
    # Collect earlier tests' garbage first, and not while children are being
    # created: an error raised from an unrelated finalizer during collection
    # keeps its traceback, and with it this frame's locals, alive.
    gc.collect()
    refs: list[weakref.ref] = []
    for index in range(CHILDREN):
        ctx = grok.main_presentation_context.create_child()
        if param is not None:
            ctx.register_tap(create_atom_value_tap(param, initial=index % 2))
        drip = grok.query(out, ctx)
        _until_sync(lambda drip=drip, index=index: drip.get() == expected(index), collect=False)
        refs.append(weakref.ref(ctx))
        del ctx, drip
    return refs


def _async_tap_releases_get_only_contexts(with_destination_param: bool) -> None:
    registry = GripRegistry()
    out = registry.add("Out", -1)
    param = registry.add("Param", 0)
    grok = Grok(registry)

    async def fetcher(params: AsyncTapParams) -> dict[Grip[Any], Any]:
        await asyncio.sleep(0)
        return {out: params.destination_params.get(param, 7)}

    tap = create_async_tap(
        provides=[out],
        destination_param_grips=[param] if with_destination_param else None,
        cleanup_delay_ms=0,
        fetcher=fetcher,
    )
    grok.main_home_context.register_tap(tap)

    try:
        if with_destination_param:
            refs = _get_only_children(grok, out, param, lambda index: index % 2)
        else:
            refs = _get_only_children(grok, out, None, lambda _index: 7)
        _until_sync(lambda: not any(ref() is not None for ref in refs))
        _until_sync(lambda: not tap._dest_context_by_id and not tap._state_by_dest_id)
        _until_sync(lambda: not tap._destination_param_unsubscribers)
    finally:
        grok.close()


def test_async_tap_releases_get_only_destination_contexts() -> None:
    _async_tap_releases_get_only_contexts(with_destination_param=False)


def test_async_tap_with_destination_params_releases_get_only_destination_contexts() -> None:
    _async_tap_releases_get_only_contexts(with_destination_param=True)


def _stream_tap_releases_get_only_contexts(with_destination_param: bool) -> None:
    registry = GripRegistry()
    out = registry.add("Out", "")
    param = registry.add("Param", 0)
    grok = Grok(registry)
    open_streams: list[int] = []

    async def events(params: AsyncStreamTapParams, cancel_event: asyncio.Event) -> AsyncIterator[Any]:
        open_streams.append(1)
        try:
            yield f"live-{params.destination_params.get(param, 0)}"
            await cancel_event.wait()
        finally:
            open_streams.pop()

    tap = create_async_stream_multi_tap(
        provides=[out],
        destination_param_grips=[param] if with_destination_param else None,
        request_key_of=lambda params: f"key-{params.destination_params.get(param, 0)}",
        subscribe=events,
        map_event=lambda _params, event: {out: event},
        cleanup_delay_ms=0,
    )
    grok.main_home_context.register_tap(tap)

    try:
        if with_destination_param:
            refs = _get_only_children(grok, out, param, lambda index: f"live-{index % 2}")
        else:
            refs = _get_only_children(grok, out, None, lambda _index: "live-0")
        _until_sync(lambda: not any(ref() is not None for ref in refs))
        _until_sync(lambda: not tap._dest_context_by_id and not tap._destination_states)
        _until_sync(lambda: not tap._destination_param_unsubscribers)
        _until_sync(lambda: not open_streams)
    finally:
        grok.close()


def test_stream_tap_releases_get_only_destination_contexts_and_closes_streams() -> None:
    _stream_tap_releases_get_only_contexts(with_destination_param=False)


def test_stream_tap_with_destination_params_releases_get_only_destination_contexts() -> None:
    _stream_tap_releases_get_only_contexts(with_destination_param=True)
