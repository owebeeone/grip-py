"""Shared fixtures for grip_core core tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from grip_core.core.grip import GripRegistry
from grip_core.core.grok import Grok


@pytest.fixture
def grok() -> Iterator[Grok]:
    """A Grok on a fresh registry, closed at teardown so no subscription outlives the test."""
    instance = Grok(GripRegistry())
    try:
        yield instance
    finally:
        instance.close()
