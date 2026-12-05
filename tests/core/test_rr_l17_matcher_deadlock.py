"""GRIP-2: TapMatcher must never block on the loop while holding its lock.

A deadlock wedges the process-wide shared loop thread, so each scenario runs in
its own interpreter under a faulthandler deadline: a regression fails with a
stack dump of every thread instead of hanging the test run.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from grip_core.core.atom_tap import create_atom_value_tap
from grip_core.core.function_tap import create_function_tap
from grip_core.core.grip import GripRegistry
from grip_core.core.grok import Grok
from grip_core.core.query import with_one_of
from grip_core.core.query_evaluator import QueryBinding

_SCENARIO_DEADLINE_S = 10
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_isolated(scenario: Callable[[], None]) -> None:
    code = (
        "import faulthandler, sys\n"
        f"faulthandler.dump_traceback_later({_SCENARIO_DEADLINE_S}, exit=True)\n"
        f"from tests.core.test_rr_l17_matcher_deadlock import {scenario.__name__}\n"
        f"{scenario.__name__}()\n"
        "faulthandler.cancel_dump_traceback_later()\n"
    )
    try:
        completed = subprocess.run(
            [sys.executable, "-c", code],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=_SCENARIO_DEADLINE_S * 3,
        )
    except subprocess.TimeoutExpired as exc:  # pragma: no cover - faulthandler exits first
        pytest.fail(f"{scenario.__name__} hung:\n{exc.stderr}")
    if completed.returncode != 0:
        pytest.fail(
            f"{scenario.__name__} failed (exit {completed.returncode}):\n"
            f"{completed.stdout}\n{completed.stderr}"
        )


def _resolved_tap(ctx: Any, grip: Any) -> Any:
    provider = ctx.get_context_node().get_resolved_providers().get(grip)
    if provider is None:
        return None
    producer = provider.get_producers().get(grip)
    return producer.tap if producer is not None else None


def _wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    start = time.perf_counter()
    while time.perf_counter() - start < timeout:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition not satisfied before timeout")


def scenario_two_condition_grips() -> None:
    registry = GripRegistry()
    grok = Grok(registry)
    mode = registry.add("Mode", "a")
    region = registry.add("Region", "eu")
    out = registry.add("Out", 0)

    matching = grok.main_presentation_context.get_or_create_matching_context("m")
    query = with_one_of(mode, "a").one_of(region, "eu").build()
    matching.add_binding(
        QueryBinding(id="b1", query=query, tap=create_atom_value_tap(out, initial=42))
    )

    drip = grok.query(out, matching.get_grip_consumer_context())
    _wait_until(lambda: drip.get() == 42)

    consumer = matching.get_grip_consumer_context()
    assert _resolved_tap(consumer, out) is not None
    matching.remove_binding("b1")
    assert _resolved_tap(consumer, out) is None
    grok.close()


def scenario_home_param_tap() -> None:
    registry = GripRegistry()
    grok = Grok(registry)
    selector = registry.add("Selector", "x")
    param = registry.add("Param", 21)
    out = registry.add("Out", 0)

    holder: dict[str, Any] = {}

    def compute(_ctx: Any) -> dict[Any, Any]:
        return {out: (holder["tap"].get_home_param_value(param) or 0) * 2}

    tap = create_function_tap(provides=[out], home_param_grips=[param], compute=compute)
    holder["tap"] = tap

    matching = grok.main_presentation_context.get_or_create_matching_context("m")
    matching.add_binding(QueryBinding(id="b1", query=with_one_of(selector, "x").build(), tap=tap))

    drip = grok.query(out, matching.get_grip_consumer_context())
    _wait_until(lambda: drip.get() == 42)

    matching.remove_binding("b1")
    grok.close()


def scenario_back_to_back_bindings_on_different_grips() -> None:
    registry = GripRegistry()
    grok = Grok(registry)
    first = registry.add("First", "a")
    second = registry.add("Second", "b")
    out_a = registry.add("OutA", 0)
    out_b = registry.add("OutB", 0)

    matching = grok.main_presentation_context.get_or_create_matching_context("m")
    consumer = matching.get_grip_consumer_context()

    # Repeat to give the original race (2 of 6 runs) plenty of chances.
    for _ in range(10):
        matching.add_binding(
            QueryBinding(
                id="a",
                query=with_one_of(first, "a").build(),
                tap=create_atom_value_tap(out_a, initial=1),
            )
        )
        matching.add_binding(
            QueryBinding(
                id="b",
                query=with_one_of(second, "b").build(),
                tap=create_atom_value_tap(out_b, initial=2),
            )
        )
        drip_a = grok.query(out_a, consumer)
        drip_b = grok.query(out_b, consumer)
        _wait_until(lambda: drip_a.get() == 1 and drip_b.get() == 2)
        matching.remove_binding("a")
        matching.remove_binding("b")
    grok.close()


def scenario_add_binding_from_loop_thread() -> None:
    registry = GripRegistry()
    grok = Grok(registry)
    mode = registry.add("Mode", "a")
    region = registry.add("Region", "eu")
    out = registry.add("Out", 0)

    matching = grok.main_presentation_context.get_or_create_matching_context("m")
    query = with_one_of(mode, "a").one_of(region, "eu").build()

    async def add_on_loop() -> None:
        matching.add_binding(
            QueryBinding(id="b1", query=query, tap=create_atom_value_tap(out, initial=7))
        )

    asyncio.run_coroutine_threadsafe(add_on_loop(), grok.get_async_loop()).result()

    drip = grok.query(out, matching.get_grip_consumer_context())
    _wait_until(lambda: drip.get() == 7)
    grok.close()


def test_add_binding_with_two_condition_grips_does_not_deadlock() -> None:
    _run_isolated(scenario_two_condition_grips)


def test_add_binding_with_home_param_tap_does_not_deadlock() -> None:
    _run_isolated(scenario_home_param_tap)


def test_back_to_back_bindings_on_different_grips_do_not_deadlock() -> None:
    _run_isolated(scenario_back_to_back_bindings_on_different_grips)


def test_add_binding_from_the_loop_thread_runs_inline() -> None:
    _run_isolated(scenario_add_binding_from_loop_thread)
