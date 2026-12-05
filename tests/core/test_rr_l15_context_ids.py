"""GRIP-14: context ids are unique while their contexts are alive."""

from __future__ import annotations

import gc
import random

import pytest

from grip_core.core.atom_tap import create_atom_value_tap
from grip_core.core.grok import Grok
from grip_core.core.grip import GripRegistry


def test_live_duplicate_context_id_is_refused_and_first_context_keeps_working() -> None:
    registry = GripRegistry()
    value = registry.add("Value", 0)
    grok = Grok(registry)
    grok.main_home_context.register_tap(create_atom_value_tap(value, initial=5))

    first = grok.main_presentation_context.create_child(context_id="dup")
    with pytest.raises(ValueError, match="dup"):
        grok.main_presentation_context.create_child(context_id="dup")

    assert grok.get_graph()["dup"].get_context() is first
    assert [p.ctx for p in first.get_parents()] == [grok.main_presentation_context]
    assert grok.query(value, first).get() == 5


def test_id_of_a_collected_context_can_be_reused() -> None:
    grok = Grok(GripRegistry())
    first = grok.main_presentation_context.create_child(context_id="reuse")
    del first
    gc.collect()

    second = grok.main_presentation_context.create_child(context_id="reuse")
    assert grok.get_graph()["reuse"].get_context() is second


def test_auto_ids_do_not_depend_on_random(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(random, "randint", lambda _a, _b: 1)
    grok = Grok(GripRegistry())
    children = [grok.main_presentation_context.create_child() for _ in range(50)]
    assert len({child.id for child in children}) == 50
