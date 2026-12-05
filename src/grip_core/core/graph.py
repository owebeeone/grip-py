"""Graph and node internals for Grok."""

from __future__ import annotations

import time
import weakref
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .drip import Drip
from .grip import Grip
from .interfaces import Grok, Tap, TapDestinationContext, TapFactory
from .task_queue import TaskHandleHolder


if TYPE_CHECKING:
    from .context import GripContext


def _is_tap_factory(candidate: object) -> bool:
    """Return True when an object behaves like a tap factory."""
    build_fn = getattr(candidate, "build", None)
    produce_fn = getattr(candidate, "produce", None)
    return callable(build_fn) and not callable(produce_fn)


@dataclass(slots=True)
class ParentRef:
    """Internal parent-edge record with priority ordering."""

    node: GripContextNode
    priority: int


@dataclass(slots=True, eq=False)
class Destination:
    """Tap destination state for a single consumer context node."""

    _dest_context_node: GripContextNode
    _tap: Tap
    _producer: ProducerRecord
    _grips: set[Grip[Any]] = field(default_factory=set, init=False)
    _cleaned: bool = field(default=False, init=False)
    _tap_context: TapDestinationContext | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self._tap_context = self._tap.create_destination_context(self)

    def get_grips(self) -> set[Grip[Any]]:
        return self._grips

    def get_tap_context(self) -> TapDestinationContext | None:
        return self._tap_context

    def get_dest_context(self) -> GripContext | None:
        return self._dest_context_node.get_context()

    def add_grip(self, grip: Grip[Any]) -> None:
        if grip in self._grips:
            return
        self._grips.add(grip)
        if self._tap_context is not None:
            cb = getattr(self._tap_context, "drip_added", None)
            if cb is not None:
                cb(grip)

    def remove_grip(self, grip: Grip[Any]) -> None:
        if grip not in self._grips:
            return
        self._grips.remove(grip)
        if self._tap_context is not None:
            cb = getattr(self._tap_context, "drip_removed", None)
            if cb is not None:
                cb(grip)

    def cleanup(self) -> None:
        if self._cleaned:
            return
        self._cleaned = True
        if self._tap_context is not None:
            cb = getattr(self._tap_context, "on_detach", None)
            if cb is not None:
                cb()


@dataclass(slots=True, init=False, eq=False)
class ProducerRecord:
    """Tap -> destinations mapping."""

    tap_factory: TapFactory | None
    tap: Tap
    outputs: set[Grip[Any]]
    _destinations: dict[GripContextNode, Destination]

    def __init__(self, tap_or_factory: Tap | TapFactory, outputs: Iterable[Grip[Any]] | None = None):
        if _is_tap_factory(tap_or_factory):
            self.tap_factory: TapFactory | None = tap_or_factory  # type: ignore[assignment]
            self.tap: Tap = tap_or_factory.build()  # type: ignore[union-attr]
        else:
            self.tap_factory = None
            self.tap = tap_or_factory  # type: ignore[assignment]
        self.outputs: set[Grip[Any]] = set(outputs or ())
        self._destinations: dict[GripContextNode, Destination] = {}

    def get_destinations(self) -> dict[GripContextNode, Destination]:
        return self._destinations

    def add_destination_grip(self, dest_node: GripContextNode, grip: Grip[Any]) -> None:
        destination = self._destinations.get(dest_node)
        if destination is None:
            destination = Destination(dest_node, self.tap, self)
            self._destinations[dest_node] = destination
            destination.add_grip(grip)
            dest_ctx = dest_node.get_context()
            if dest_ctx is not None:
                self.tap.on_connect(dest_ctx, grip)
            return

        destination.add_grip(grip)
        dest_ctx = dest_node.get_context()
        if dest_ctx is not None:
            self.tap.produce(dest_context=dest_ctx)

    def remove_destination_for_context(self, dest_node: GripContextNode) -> None:
        destination = self._destinations.pop(dest_node, None)
        if destination is None:
            return
        destination.cleanup()

    def remove_destination_grip_for_context(self, dest_node: GripContextNode, grip: Grip[Any]) -> None:
        destination = self._destinations.get(dest_node)
        if destination is None or grip not in destination.get_grips():
            return
        dest_ctx = dest_node.get_context()
        if len(destination.get_grips()) > 1:
            # Other grips keep the destination: the tap sees it still registered.
            if dest_ctx is not None:
                self.tap.on_disconnect(dest_ctx, grip)
            destination.remove_grip(grip)
            return
        # Last grip: drop the destination first so the tap sees it has left and
        # releases its per-destination state.
        destination.remove_grip(grip)
        self.remove_destination_for_context(dest_node)
        if dest_ctx is not None:
            self.tap.on_disconnect(dest_ctx, grip)

    def detach(self) -> None:
        """Detach all destinations and release the tap."""
        for destination in tuple(self._destinations.values()):
            destination.cleanup()
        self._destinations.clear()
        self.tap.on_detach()

    def publish(
        self,
        values: dict[Grip[Any], Any],
        updater: Callable[[GripContext, Grip[Any], Any], None],
    ) -> int:
        count = 0
        dead_nodes: list[GripContextNode] = []
        for node, destination in tuple(self._destinations.items()):
            dest_ctx = node.get_context()
            if dest_ctx is None:
                dead_nodes.append(node)
                continue
            for grip in tuple(destination.get_grips()):
                if grip in self.outputs and grip in values:
                    updater(dest_ctx, grip, values[grip])
                    count += 1
        for node in dead_nodes:
            self.remove_destination_for_context(node)
        return count

    def publish_to_destination(
        self,
        dest_context: GripContext,
        values: dict[Grip[Any], Any],
        updater: Callable[[GripContext, Grip[Any], Any], None],
    ) -> int:
        for node, destination in self._destinations.items():
            if node.get_context() is dest_context:
                count = 0
                for grip in tuple(destination.get_grips()):
                    if grip in self.outputs and grip in values:
                        updater(dest_context, grip, values[grip])
                        count += 1
                return count
        return 0


@dataclass(slots=True)
class ContextOwnership:
    """Strong references owned by a live context rather than its indexed node."""

    parents: dict[GripContextNode, GripContext] = field(default_factory=dict)
    producers: dict[Grip[Any], ProducerRecord] = field(default_factory=dict)
    producer_stacks: dict[Grip[Any], list[ProducerRecord]] = field(default_factory=dict)
    producer_by_tap: dict[object, ProducerRecord] = field(default_factory=dict)
    consumers: dict[Grip[Any], Drip[Any]] = field(default_factory=dict)
    # Drips dropped at zero subscribers; revived if something still holds them.
    deleted_consumers: dict[Grip[Any], weakref.ReferenceType[Drip[Any]]] = field(
        default_factory=dict
    )


@dataclass(init=False, eq=False)
class GripContextNode:
    """Internal node for a GripContext."""

    grok: Grok
    id: str
    context_ref: weakref.ReferenceType[GripContext]
    parents: list[ParentRef]
    children: list[GripContextNode]
    handle_holder: TaskHandleHolder
    resolved_providers: dict[Grip[Any], GripContextNode]
    last_seen: float

    def __init__(self, grok: Grok, ctx: GripContext):
        self.grok = grok
        self.id = ctx.id
        self.context_ref: weakref.ReferenceType[GripContext] = weakref.ref(ctx)
        self.parents: list[ParentRef] = []
        self.children: list[GripContextNode] = []
        self.handle_holder = TaskHandleHolder()

        self.resolved_providers: dict[Grip[Any], GripContextNode] = {}
        self.last_seen = time.time()

    def touch(self) -> None:
        self.last_seen = time.time()

    def get_last_seen(self) -> float:
        return self.last_seen

    def submit_task(self, callback: Callable[[], None], priority: int) -> None:
        self.grok.submit_task(callback, priority, self.handle_holder)

    def submit_weak_task(self, callback: Callable[[], None]) -> None:
        # Simplified policy: strongly schedule callback for deterministic delivery.
        self.grok.submit_weak_task(callback, self.handle_holder)

    def get_context(self) -> GripContext | None:
        return self.context_ref()

    def get_parent_nodes(self) -> list[GripContextNode]:
        return [p.node for p in self.parents]

    def get_parents_with_priority(self) -> tuple[ParentRef, ...]:
        return tuple(self.parents)

    def get_children_nodes(self) -> list[GripContextNode]:
        return self.children

    def is_root(self) -> bool:
        return len(self.parents) == 0

    def add_parent(self, parent: GripContextNode, priority: int = 0) -> None:
        existing = next((p for p in self.parents if p.node is parent), None)
        if existing is not None:
            existing.priority = priority
            self.parents.sort(key=lambda p: p.priority)
            return
        ctx = self.get_context()
        parent_ctx = parent.get_context()
        if ctx is not None and parent_ctx is not None:
            ctx._graph_ownership.parents[parent] = parent_ctx
        self.parents.append(ParentRef(parent, priority))
        self.parents.sort(key=lambda p: p.priority)
        if self not in parent.children:
            parent.children.append(self)

    def remove_parent(self, parent: GripContextNode) -> None:
        idx = next((i for i, p in enumerate(self.parents) if p.node is parent), -1)
        if idx < 0:
            raise ValueError(f"Parent {parent.id} is not a parent of {self.id}")
        self.parents.pop(idx)
        ctx = self.get_context()
        if ctx is not None:
            ctx._graph_ownership.parents.pop(parent, None)
        try:
            parent.children.remove(self)
        except ValueError:
            pass

    @property
    def producers(self) -> dict[Grip[Any], ProducerRecord]:
        ctx = self.get_context()
        return ctx._graph_ownership.producers if ctx is not None else {}

    @property
    def producer_stacks(self) -> dict[Grip[Any], list[ProducerRecord]]:
        ctx = self.get_context()
        return ctx._graph_ownership.producer_stacks if ctx is not None else {}

    @property
    def producer_by_tap(self) -> dict[object, ProducerRecord]:
        ctx = self.get_context()
        return ctx._graph_ownership.producer_by_tap if ctx is not None else {}

    @property
    def consumers(self) -> dict[Grip[Any], Drip[Any]]:
        ctx = self.get_context()
        return ctx._graph_ownership.consumers if ctx is not None else {}

    @property
    def deleted_consumers(self) -> dict[Grip[Any], weakref.ReferenceType[Drip[Any]]]:
        ctx = self.get_context()
        return ctx._graph_ownership.deleted_consumers if ctx is not None else {}

    def get_producers(self) -> dict[Grip[Any], ProducerRecord]:
        return self.producers

    def get_consumers(self) -> dict[Grip[Any], Drip[Any]]:
        return self.consumers

    def get_resolved_providers(self) -> dict[Grip[Any], GripContextNode]:
        return self.resolved_providers

    def set_resolved_provider(self, grip: Grip[Any], node: GripContextNode) -> None:
        self.resolved_providers[grip] = node

    def record_producer(self, grip: Grip[Any], rec: ProducerRecord) -> None:
        stack = self.producer_stacks.get(grip)
        if stack is None:
            stack = []
            self.producer_stacks[grip] = stack
        if rec in stack:
            stack.remove(rec)
        stack.append(rec)
        self.producers[grip] = rec
        self.touch()

    def get_or_create_producer_record(
        self,
        tap_or_factory: Tap | TapFactory,
        outputs: Iterable[Grip[Any]] | None = None,
    ) -> ProducerRecord:
        rec = self.producer_by_tap.get(tap_or_factory)
        if rec is not None:
            return rec

        rec = ProducerRecord(tap_or_factory, outputs)
        self.remember_producer_record(rec)
        return rec

    def remember_producer_record(self, rec: ProducerRecord) -> None:
        records = self.producer_by_tap
        records[rec.tap] = rec
        if rec.tap_factory is not None:
            records[rec.tap_factory] = rec

    def get_producer_record(self, tap_or_factory: Tap | TapFactory) -> ProducerRecord | None:
        return self.producer_by_tap.get(tap_or_factory)

    def _remove_tap(self, tap: Tap | TapFactory) -> list[Grip[Any]]:
        rec = self.producer_by_tap.get(tap)
        if rec is None:
            return []

        affected: list[Grip[Any]] = []
        for grip, stack in tuple(self.producer_stacks.items()):
            if rec not in stack:
                continue
            stack = [producer for producer in stack if producer is not rec]
            affected.append(grip)
            if stack:
                self.producer_stacks[grip] = stack
                self.producers[grip] = stack[-1]
            else:
                self.producer_stacks.pop(grip, None)
                self.producers.pop(grip, None)

        self.producer_by_tap.pop(tap, None)
        self.producer_by_tap.pop(rec.tap, None)
        if rec.tap_factory is not None:
            self.producer_by_tap.pop(rec.tap_factory, None)
        rec.detach()
        return affected

    def record_consumer(self, grip: Grip[Any], drip: Drip[Any]) -> None:
        self.consumers[grip] = drip
        self.touch()

        # An externally retained drip keeps its source context reachable.
        ctx = self.get_context()

        def on_first() -> None:
            if ctx is not None:
                self.grok.resolver.add_consumer(ctx, grip)

        drip.add_on_first_subscriber(on_first)

    def get_or_create_consumer(self, grip: Grip[Any]) -> Drip[Any]:
        live = self.get_live_drip_for_grip(grip)
        if live is not None:
            return live

        # A drip dropped at zero subscribers may still be held by a caller; revive it
        # so that holder keeps receiving values. Its lifecycle hooks are still installed.
        deleted_ref = self.deleted_consumers.pop(grip, None)
        old = deleted_ref() if deleted_ref is not None else None
        if old is not None:
            if not old.has_subscribers():
                old.next(grip.default)
            self.consumers[grip] = old
            self.touch()
            return old

        drip = Drip(initial=grip.default, loop=self.grok.get_async_loop())
        self.record_consumer(grip, drip)

        def on_zero() -> None:
            # A late cleanup from an earlier round must not remove a revived drip.
            if self.consumers.get(grip) is drip:
                self.remove_consumer_for_grip(grip)

        drip.add_on_zero_subscribers(on_zero)
        return drip

    def get_live_drip_for_grip(self, grip: Grip[Any]) -> Drip[Any] | None:
        return self.consumers.get(grip)

    def notify_consumers(self, grip: Grip[Any], value: Any) -> int:
        drip = self.get_live_drip_for_grip(grip)
        if drip is None:
            return 0
        drip.next(value)
        return 1

    def unregister_source(self, grip: Grip[Any]) -> None:
        provider = self.resolved_providers.get(grip)
        if provider is not None:
            provider.remove_destination_for_context(grip, self)

    def remove_destination_for_context(self, grip: Grip[Any], dest: GripContextNode) -> None:
        producer = self.producers.get(grip)
        if producer is not None:
            producer.remove_destination_grip_for_context(dest, grip)

    def remove_consumer_for_grip(self, grip: Grip[Any]) -> None:
        drip = self.consumers.pop(grip, None)
        if drip is not None:
            self.deleted_consumers[grip] = weakref.ref(drip)
        self.unregister_source(grip)
        self.resolved_providers.pop(grip, None)

    def purge_dangling_drips(self) -> int:
        return len(self.consumers)


@dataclass(slots=True, init=False, eq=False)
class GrokGraph:
    """Graph container for context nodes."""

    _grok: Grok
    _nodes: dict[str, GripContextNode]
    _weak_nodes: dict[str, weakref.ReferenceType[GripContextNode]]
    _collected: list[weakref.ReferenceType[GripContextNode]]

    def __init__(self, grok: Grok):
        self._grok = grok
        self._nodes: dict[str, GripContextNode] = {}
        self._weak_nodes: dict[str, weakref.ReferenceType[GripContextNode]] = {}
        # Nodes whose context was collected. A context finalizer only appends here
        # (it may run on any thread, at any allocation); the graph is changed later,
        # at a known point, by reap_collected().
        self._collected: list[weakref.ReferenceType[GripContextNode]] = []

    def ensure_node(self, ctx: GripContext) -> GripContextNode:
        self.reap_collected()
        prior = self._nodes.get(ctx.id)
        if prior is not None:
            existing = prior.get_context()
            if existing is ctx:
                prior.touch()
                return prior
            if existing is not None:
                raise ValueError(f"Context id {ctx.id!r} is already used by a live context")
            self.clear_context_node(prior)

        node = GripContextNode(self._grok, ctx)
        self._nodes[ctx.id] = node
        self._weak_nodes[ctx.id] = weakref.ref(node)
        finalizer = weakref.finalize(ctx, self._collected.append, weakref.ref(node))
        finalizer.atexit = False
        node.touch()
        return node

    def reap_collected(self) -> None:
        """Remove the nodes of contexts that have been garbage collected."""
        while self._collected:
            node = self._collected.pop()()
            if node is None or node.get_context() is not None:
                continue
            if self._nodes.get(node.id) is not node:
                # Already replaced by a live context with the same id.
                continue
            self.clear_context_node(node)
            if self._nodes.get(node.id) is node:
                self._nodes.pop(node.id)

    def get_node(self, ctx: GripContext) -> GripContextNode | None:
        node = self._nodes.get(ctx.id)
        return node if node is not None and node.get_context() is ctx else None

    def get_node_by_id(self, node_id: str) -> GripContextNode | None:
        return self._nodes.get(node_id)

    def snapshot(self) -> dict[str, GripContextNode]:
        return dict(self._nodes)

    def has_cycle(self, new_node: GripContextNode) -> bool:
        todo = set(new_node.get_children_nodes())
        seen: set[GripContextNode] = set()
        stack: list[GripContextNode] = []

        def visit(node: GripContextNode) -> bool:
            todo.discard(node)
            if node in seen:
                return False
            seen.add(node)
            stack.append(node)
            for parent in node.get_parent_nodes():
                if parent in stack:
                    return True
                if visit(parent):
                    return True
            stack.pop()
            return False

        while todo:
            node = next(iter(todo))
            if visit(node):
                return True
        return False

    def notify_consumers(self, dest_ctx: GripContext, grip: Grip[Any], value: Any) -> int:
        node = self.get_node(dest_ctx)
        if node is None:
            return 0
        return node.notify_consumers(grip, value)

    def snapshot_sanity_check(
        self,
        *,
        prune_orphans: bool = True,
    ) -> tuple[dict[str, GripContextNode], set[GripContextNode], set[GripContextNode]]:
        all_nodes = self.snapshot()
        missing_nodes: set[GripContextNode] = set()
        for node in all_nodes.values():
            orphans = {child for child in node.children if all_nodes.get(child.id) is not child}
            missing_nodes.update(orphans)
            if prune_orphans and orphans:
                node.children[:] = [child for child in node.children if child not in orphans]

        nodes_not_reaped: set[GripContextNode] = set()
        stale_keys: list[str] = []
        for node_id, ref in self._weak_nodes.items():
            node = ref()
            if node is None:
                stale_keys.append(node_id)
            elif all_nodes.get(node.id) is not node:
                nodes_not_reaped.add(node)
        if prune_orphans:
            for key in stale_keys:
                self._weak_nodes.pop(key, None)

        return all_nodes, missing_nodes, nodes_not_reaped

    def gc_sweep(self) -> None:
        self.reap_collected()
        nodes_to_delete: list[GripContextNode] = []
        for node in self._nodes.values():
            context_gone = node.get_context() is None
            no_consumers = node.purge_dangling_drips() == 0
            if context_gone and no_consumers and len(node.children) == 0:
                nodes_to_delete.append(node)

        for node in nodes_to_delete:
            if self._nodes.get(node.id) is not node:
                continue
            self.clear_context_node(node)
            if self._nodes.get(node.id) is node:
                self._nodes.pop(node.id)

        for node in self._nodes.values():
            valid_children = [child for child in node.children if self._nodes.get(child.id) is child]
            if len(valid_children) != len(node.children):
                node.children[:] = valid_children

    def clear_context_node(self, node: GripContextNode) -> None:
        for drip in tuple(node.consumers.values()):
            drip.unsubscribe_all()
        node.consumers.clear()
        for grip in tuple(node.resolved_providers):
            node.remove_consumer_for_grip(grip)

        for parent_ref in tuple(node.parents):
            try:
                node.remove_parent(parent_ref.node)
            except ValueError:
                pass

        for child in tuple(node.children):
            try:
                child.remove_parent(node)
            except ValueError:
                try:
                    node.children.remove(child)
                except ValueError:
                    pass

        node.parents.clear()
        node.children.clear()
