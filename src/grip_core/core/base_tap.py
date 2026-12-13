"""Base Tap implementation."""

from __future__ import annotations

import asyncio
import threading
import weakref
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from threading import RLock
from typing import Any

from .grip import Grip
from .interfaces import Destination, Grok, GripContext, ProducerRecord
from .tap import TapDestinationContext


@dataclass(init=False, eq=False)
class BaseTap(ABC):
    """Base class for concrete taps."""

    provides: tuple[Grip[Any], ...] = field(init=False)
    destination_param_grips: tuple[Grip[Any], ...] = field(init=False)
    home_param_grips: tuple[Grip[Any], ...] = field(init=False)
    _home_context: GripContext | None = field(init=False)
    _engine: Grok | None = field(init=False)
    _producer: ProducerRecord | None = field(init=False)
    _home_param_values: dict[Grip[Any], Any] = field(init=False)
    _home_param_unsubscribers: list[Callable[[], None]] = field(init=False)
    _destination_param_values: dict[str, dict[Grip[Any], Any]] = field(init=False)
    _destination_param_unsubscribers: dict[str, list[Callable[[], None]]] = field(init=False)
    _param_lock: RLock = field(init=False)
    _watched_destination_refs: dict[str, weakref.ref[GripContext]] = field(init=False)

    def __init__(
        self,
        *,
        provides: Iterable[Grip[Any]],
        destination_param_grips: Iterable[Grip[Any]] | None = None,
        home_param_grips: Iterable[Grip[Any]] | None = None,
    ):
        self.provides: tuple[Grip[Any], ...] = tuple(provides)
        if not self.provides:
            raise ValueError("Tap must provide at least one grip")
        self.destination_param_grips = tuple(destination_param_grips or ())
        self.home_param_grips = tuple(home_param_grips or ())
        self._home_context: GripContext | None = None
        self._engine: Grok | None = None
        self._producer: ProducerRecord | None = None
        self._home_param_values: dict[Grip[Any], Any] = {}
        self._home_param_unsubscribers: list[Callable[[], None]] = []
        self._destination_param_values: dict[str, dict[Grip[Any], Any]] = {}
        self._destination_param_unsubscribers: dict[str, list[Callable[[], None]]] = {}
        self._param_lock = RLock()
        self._watched_destination_refs: dict[str, weakref.ref[GripContext]] = {}

    def get_home_context(self) -> GripContext | None:
        return self._home_context

    def get_provides(self) -> Iterable[Grip[Any]]:
        return self.provides

    def on_attach(self, home_context: GripContext) -> None:
        self._home_context = home_context
        self._engine = home_context.get_grok()
        node = home_context._get_context_node()
        self._producer = node.get_or_create_producer_record(self, self.provides)
        for grip in self.provides:
            node.record_producer(grip, self._producer)
        self._bind_home_param_subscriptions()

    def on_detach(self) -> None:
        self._clear_home_param_subscriptions()
        with self._param_lock:
            self._home_context = None
            self._engine = None
            self._producer = None
            self._watched_destination_refs.clear()
            all_unsubscribers = tuple(self._destination_param_unsubscribers.values())
            self._destination_param_unsubscribers.clear()
            self._destination_param_values.clear()
        for unsubscribers in all_unsubscribers:
            for unsubscribe in unsubscribers:
                unsubscribe()

    def on_connect(self, dest_context: GripContext, grip: Grip[Any]) -> None:
        self._watch_destination_context(dest_context)
        if self._bind_destination_param_subscriptions(dest_context):
            self.produce(dest_context=dest_context)

    def on_disconnect(self, dest_context: GripContext, grip: Grip[Any]) -> None:
        if self._producer is None:
            self._clear_destination_param_subscriptions_for_context_id(dest_context.id)
            return
        has_destination = any(
            node.id == dest_context.id for node in self._producer.get_destinations()
        )
        if not has_destination:
            self._clear_destination_param_subscriptions_for_context_id(dest_context.id)

    @abstractmethod
    def produce(self, *, dest_context: GripContext | None = None) -> None:
        """Publish output values."""

    def _watch_destination_context(self, dest_context: GripContext) -> None:
        """Release tap-side state for ``dest_context`` once it is garbage collected.

        Taps hold destination contexts only weakly. A consumer that only calls
        ``query(...).get()`` never unsubscribes, so no disconnect arrives; this
        watch is what lets such a context be collected and its parameter
        subscriptions, request state and streams be released.
        """
        destination_id = dest_context.id
        with self._param_lock:
            engine = self._engine
            if engine is None:
                return
            existing = self._watched_destination_refs.get(destination_id)
            if existing is not None and existing() is dest_context:
                return
            loop = engine.get_async_loop()
            tap_ref = weakref.ref(self)

            def on_collected(ref: weakref.ref[GripContext]) -> None:
                # Runs inside garbage collection on any thread: only hand off.
                tap = tap_ref()
                if tap is None:
                    return
                try:
                    loop.call_soon_threadsafe(
                        tap._on_destination_context_collected, destination_id, ref
                    )
                except RuntimeError:
                    pass  # engine loop closed; nothing left to release

            self._watched_destination_refs[destination_id] = weakref.ref(
                dest_context, on_collected
            )

    def _on_destination_context_collected(
        self, destination_id: str, ref: weakref.ref[GripContext]
    ) -> None:
        """Engine-loop handler for a collected destination context."""
        with self._param_lock:
            if self._watched_destination_refs.get(destination_id) is not ref:
                return  # tap detached, or a newer context reused the id
            del self._watched_destination_refs[destination_id]
        self._clear_destination_param_subscriptions_for_context_id(destination_id)
        self._release_collected_destination(destination_id)

    def _release_collected_destination(self, destination_id: str) -> None:
        """Drop subclass state for a collected destination. Runs on the engine loop."""

    def produce_on_dest_params(self, dest_context: GripContext, grip: Grip[Any]) -> None:
        self.produce(dest_context=dest_context)

    def produce_on_home_params(self, grip: Grip[Any]) -> None:
        self.produce()

    def publish(self, values: dict[Grip[Any], Any], dest_context: GripContext | None = None) -> int:
        """Publish output values to destination(s)."""
        if self._producer is None or self._engine is None:
            return 0

        value_map = {grip: value for grip, value in values.items() if grip in self.provides}
        if not value_map:
            return 0

        def updater(ctx: GripContext, grip: Grip[Any], value: Any) -> None:
            self._engine.notify_consumers(ctx, grip, value)

        if dest_context is None:
            return self._producer.publish(value_map, updater)
        return self._producer.publish_to_destination(dest_context, value_map, updater)

    def _destination_grips(self, ctx: GripContext) -> frozenset[Grip[Any]]:
        """Return the grips this tap currently serves to ``ctx``."""
        if self._producer is None:
            return frozenset()
        destination = self._producer.get_destinations().get(ctx._get_context_node())
        if destination is None:
            return frozenset()
        return frozenset(destination.get_grips())

    def create_destination_context(self, destination: Destination) -> TapDestinationContext | None:
        return None

    def get_home_param_value(self, grip: Grip[Any] | None) -> Any:
        if grip is None:
            return None
        with self._param_lock:
            return self._home_param_values.get(grip, grip.default)

    def get_home_param_values(self) -> dict[Grip[Any], Any]:
        with self._param_lock:
            return dict(self._home_param_values)

    def get_destination_param_value(self, dest_context: GripContext, grip: Grip[Any]) -> Any:
        with self._param_lock:
            return self._destination_param_values.get(dest_context.id, {}).get(grip, grip.default)

    def get_destination_param_values(self, dest_context: GripContext) -> dict[Grip[Any], Any]:
        with self._param_lock:
            return dict(self._destination_param_values.get(dest_context.id, {}))

    def _bind_home_param_subscriptions(self) -> None:
        if self._engine is None or self._home_context is None or not self.home_param_grips:
            return
        self._clear_home_param_subscriptions()
        for grip in self.home_param_grips:
            drip = self._engine.query(grip, self._home_context)
            snapshot = drip.get()
            with self._param_lock:
                self._home_param_values[grip] = snapshot

            async def on_value(value: Any, *, current_grip: Grip[Any] = grip) -> None:
                with self._param_lock:
                    self._home_param_values[current_grip] = value
                self.produce_on_home_params(current_grip)

            unsubscribe = self._subscribe_async_skip_initial(
                drip.subscribe_async, on_value, snapshot=snapshot
            )
            self._home_param_unsubscribers.append(unsubscribe)

    def _clear_home_param_subscriptions(self) -> None:
        with self._param_lock:
            unsubscribers = tuple(self._home_param_unsubscribers)
            self._home_param_unsubscribers.clear()
            self._home_param_values.clear()
        for unsubscribe in unsubscribers:
            unsubscribe()

    def _bind_destination_param_subscriptions(self, dest_context: GripContext) -> bool:
        """Return false if the destination left while its parameters were binding."""
        context_id = dest_context.id
        with self._param_lock:
            engine = self._engine
            if engine is None:
                return False
            if not self.destination_param_grips or context_id in self._destination_param_values:
                return True
            # The map identity belongs to this connection only. A detach or
            # disconnect invalidates it even when the same context reconnects.
            values: dict[Grip[Any], Any] = {}
            self._destination_param_values[context_id] = values
            unsubscribers: list[Callable[[], None]] = []
            self._destination_param_unsubscribers[context_id] = unsubscribers

        # Query and subscription can call back into the resolver or wait for
        # the engine loop. Never hold the parameter lock across those calls.
        for grip in self.destination_param_grips:
            drip = engine.query(grip, dest_context)
            snapshot = drip.get()
            with self._param_lock:
                if self._destination_param_values.get(context_id) is not values:
                    return False
                values[grip] = snapshot

            async def on_value(
                value: Any,
                *,
                current_grip: Grip[Any] = grip,
                ctx_ref: weakref.ref[GripContext] = weakref.ref(dest_context),
            ) -> None:
                # Weak: this callback lives in the parameter drip's subscriber
                # set and must not keep the destination context alive.
                ctx = ctx_ref()
                if ctx is None:
                    return
                with self._param_lock:
                    if self._destination_param_values.get(ctx.id) is not values:
                        return
                    values[current_grip] = value
                self.produce_on_dest_params(ctx, current_grip)

            unsubscribe = self._subscribe_async_skip_initial(
                drip.subscribe_async, on_value, snapshot=snapshot
            )
            with self._param_lock:
                if self._destination_param_values.get(context_id) is values:
                    unsubscribers.append(unsubscribe)
                    continue
            # Detach could not see this handle because subscribe was in flight.
            unsubscribe()
            return False
        return True

    def _clear_destination_param_subscriptions_for_context_id(self, context_id: str) -> None:
        with self._param_lock:
            unsubscribers = tuple(self._destination_param_unsubscribers.pop(context_id, ()))
            self._destination_param_values.pop(context_id, None)
        for unsubscribe in unsubscribers:
            unsubscribe()

    def _run_on_engine_loop(self, fn: Callable[..., None], *args: Any) -> None:
        """Run ``fn(*args)`` on the engine's shared loop and wait for it.

        Inline when the caller is already on that loop. From any other thread
        (a synchronous caller, a caller inside its own ``asyncio.run``, a GUI
        thread) the call is handed to the loop and this blocks until it has
        run, so state is settled when the caller continues, exactly as for an
        inline call. ``fn`` must not await; it may create tasks on the loop.
        Raises ``RuntimeError`` if the engine loop has been closed. Does
        nothing when the tap is not attached.
        """
        engine = self._engine
        if engine is None:
            return
        loop = engine.get_async_loop()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            fn(*args)
            return

        done = threading.Event()
        outcome: list[BaseException] = []

        def run() -> None:
            try:
                fn(*args)
            except BaseException as exc:  # re-raised in the calling thread
                outcome.append(exc)
            finally:
                done.set()

        loop.call_soon_threadsafe(run)
        while not done.wait(0.1):
            if loop.is_closed():
                raise RuntimeError("Grok async loop closed before the tap call ran")
        if outcome:
            raise outcome[0]

    @staticmethod
    def _subscribe_async_skip_initial(
        subscribe_fn: Callable[[Callable[[Any], Awaitable[None]]], Callable[[], None]],
        callback: Callable[[Any], Awaitable[None]],
        *,
        snapshot: Any,
    ) -> Callable[[], None]:
        """Subscribe, skipping the initial delivery only when it echoes ``snapshot``.

        The drip may change between reading ``snapshot`` and the subscription taking
        effect; that first value is then a real update and is delivered.
        """
        is_first = True

        async def wrapped(value: Any) -> None:
            nonlocal is_first
            if is_first:
                is_first = False
                if _same_param_value(value, snapshot):
                    return
            await callback(value)

        return subscribe_fn(wrapped)


def _same_param_value(a: Any, b: Any) -> bool:
    if a is b:
        return True
    try:
        return bool(a == b)
    except Exception:
        return False
