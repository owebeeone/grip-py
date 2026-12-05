"""Read-only presentation of Grip's graph snapshots, independent of Qt."""

from collections import defaultdict
from dataclasses import asdict, dataclass
import json
from math import isfinite
from pathlib import Path

from grip_core import GraphDump, GraphDumpOptions, GripGraphDumper, Grok


@dataclass(frozen=True, slots=True)
class GraphRow:
    key: str
    name: str
    value: str
    relationship: str
    children: tuple["GraphRow", ...] = ()


@dataclass(frozen=True, slots=True)
class GraphFrame:
    snapshot: GraphDump
    contexts: tuple[GraphRow, ...]
    changed_values: frozenset[str]

    def write_json(self, path: Path) -> None:
        body = json.dumps(_json_safe(asdict(self.snapshot)), ensure_ascii=False, allow_nan=False, indent=2)
        path.write_text(body + "\n", encoding="utf-8")


def _json_safe(value: object) -> object:
    if isinstance(value, float) and not isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _preview(value: object) -> str:
    return json.dumps(_json_safe(value), ensure_ascii=False, sort_keys=True, default=str)


class GraphModel:
    def __init__(self, grok: Grok) -> None:
        self._dumper = GripGraphDumper(grok, opts=GraphDumpOptions(max_value_length=160))
        self._previews: dict[str, tuple[str, str | None]] | None = None

    def refresh(self) -> GraphFrame:
        snapshot = self._dumper.dump()
        providers = {tap.key: tap for tap in snapshot.nodes.taps}
        children: dict[str, list[GraphRow]] = defaultdict(list)
        for tap in sorted(providers.values(), key=lambda entry: entry.key):
            destinations = ", ".join(sorted(dest.context for dest in tap.destinations)) or "none"
            children[tap.publisher_context].append(GraphRow(
                tap.key,
                f"Provider {tap.class_name} [{tap.key}]",
                ", ".join(tap.provides_grips),
                f"Destinations: {destinations}",
            ))
        previews = {}
        for drip in sorted(snapshot.nodes.drips, key=lambda entry: (entry.grip, entry.key)):
            value = _preview(drip.value_preview)
            previews[drip.key] = (value, drip.provider_tap)
            provider = providers.get(drip.provider_tap) if drip.provider_tap else None
            label = f"{provider.class_name} [{provider.key}]" if provider else drip.provider_tap or "none"
            subscribers = drip.subscriber_count if drip.subscriber_count is not None else "unknown"
            children[drip.dest_context].append(GraphRow(
                drip.key,
                f"Consumer {drip.grip} [{drip.key}]",
                value,
                f"Provider: {label} · Subscribers: {subscribers}",
            ))
        contexts = []
        for context in sorted(snapshot.nodes.contexts, key=lambda entry: entry.key):
            parents = ", ".join(f"{link['ctx']} ({link['priority']})" for link in context.parents)
            descendants = ", ".join(sorted(context.children))
            contexts.append(GraphRow(
                context.key,
                f"{context.label or context.type} [{context.key}]",
                context.gc_status,
                f"Parents: {parents or 'none'} · Children: {descendants or 'none'}",
                tuple(children[context.key]),
            ))
        previous = self._previews
        self._previews = previews
        changed = frozenset(
            key for key, value in previews.items()
            if previous is not None and previous.get(key) != value
        )
        return GraphFrame(snapshot, tuple(contexts), changed)
