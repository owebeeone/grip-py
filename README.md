# grip-core-py

GRIP for Python: a reactive state graph. You declare named, typed values
(**grips**), register **taps** that provide them in a tree of **contexts**, and
read them through **drips**: live values that update when their inputs change.
Taps can be plain values, functions of other grips, async fetchers, or
long-lived streams; the engine resolves each consumer to the nearest tap that
provides the grip it asks for.

- PyPI distribution: `grip-core-py`
- Import package: `grip_core`
- Python: 3.12 or later; no runtime dependencies
- Source: <https://github.com/owebeeone/grip-py>
- License: LGPL-2.1-or-later

GRIP also has a TypeScript implementation,
[grip-core](https://github.com/owebeeone/grip-core), whose design notes
describe the shared model. For reactive Python UIs built on GRIP, see
[grip-pyrolyze](https://github.com/owebeeone/grip-pyrolyze).

## Install

```bash
pip install grip-core-py
```

The optional live-graph viewer needs Qt:

```bash
pip install "grip-core-py[debug]"
```

## Quick start

```python
import threading

from grip_core import GripRegistry, Grok, create_atom_value_tap, create_function_tap

registry = GripRegistry()
celsius = registry.add("Celsius", 0.0)
fahrenheit = registry.add("Fahrenheit", 32.0)

grok = Grok(registry)

# An atom tap holds a value you set directly.
celsius_tap = create_atom_value_tap(celsius, initial=20.0)
grok.main_home_context.register_tap(celsius_tap)

# A function tap derives its outputs from home parameters.
grok.main_home_context.register_tap(
    create_function_tap(
        provides=[fahrenheit],
        home_param_grips=[celsius],
        compute=lambda args: {fahrenheit: args.get_home_param(celsius) * 9 / 5 + 32},
    )
)

# Consumers query a grip from a context and get a drip (a live value).
drip = grok.query(fahrenheit, grok.main_presentation_context)
print(drip.get())  # 68.0

changed = threading.Event()

def on_change(value):
    print("now", value, "on", threading.current_thread().name)
    if value == 212.0:
        changed.set()

unsubscribe = drip.subscribe(on_change)  # first call runs here, with 68.0
celsius_tap.set(100.0)
changed.wait(timeout=1)  # later calls arrive on the grip async loop thread
print(drip.get())  # 212.0

unsubscribe()
grok.close()
```

## Threading

- The engine runs one shared asyncio loop on a daemon thread named
  `grip-core-async-loop`.
- `drip.subscribe(callback)` calls `callback` once, synchronously, with the
  current value. Every later call runs on the grip async loop thread, not on the
  thread that changed the value. Hand work to your own thread or UI event loop
  from there (for example with `loop.call_soon_threadsafe` or a Qt signal).
- `drip.subscribe_async(coroutine_function)` delivers values in order to an
  async callback on that same loop.
- Async fetchers (`create_async_tap`) and stream subscribers
  (`create_async_stream_multi_tap`) always run on the engine's loop, whichever
  thread registered the tap. Clients bound to a loop, such as `aiohttp`
  sessions or websocket connections, must be created inside the fetcher or
  subscriber, on that loop, not ahead of time on another loop.
  `Grok.get_async_loop()` returns the loop.
- Call `grok.close()` at shutdown. It detaches every tap and removes all drip
  subscriptions.

## Grip identity

Grips use canonical scoped keys:

- Every grip has `scope` and `name`.
- Canonical key format is `<scope>:<name>`.
- Default scope is `app`.

```python
from grip_core import GripRegistry

registry = GripRegistry()

theme = registry.add("Theme", "light")
session_theme = registry.add("Theme", "dark", scope="session")

assert theme.key == "app:Theme"
assert session_theme.key == "session:Theme"
```

## Keyed contexts

Cache named child or matching contexts on a parent context:

```python
child = parent.get_or_create_child_context("weather:left", init=setup_column)
matching = parent.get_or_create_matching_context("coin:A", init=setup_coin_matcher)
```

- `init` runs once when a new live entry is created. Use stable named functions.
- Same key under different parents does not collide.
- `get_or_create_matching_context` creates `parent → home → presentation`.
  Register column inputs on home; read outputs from presentation.

See [GRIP_CONTEXT.md](https://github.com/owebeeone/grip-core/blob/main/GRIP_CONTEXT.md)
for parameter semantics.

## Async taps

Use `create_async_tap` for one-shot fetch/response flows and
`create_async_stream_multi_tap` for long-lived subscriptions (websockets, tick
feeds).

```python
from grip_core import AsyncStreamRetryConfig, create_async_stream_multi_tap

tap = create_async_stream_multi_tap(
    provides=[PRICE, STATUS],
    destination_param_grips=[PRODUCT],
    request_key_of=lambda params: f"feed:{params.destination_params[PRODUCT]}",
    subscribe=websocket_iterable,
    map_event=lambda params, event: {PRICE: event.price, STATUS: event.status},
    retry=AsyncStreamRetryConfig(initial_delay_ms=1000, max_delay_ms=30_000),
)
```

See [GRIP_ASYNC_TAPS.md](https://github.com/owebeeone/grip-core/blob/main/GRIP_ASYNC_TAPS.md),
[GRIP_STREAM_TAPS.md](https://github.com/owebeeone/grip-core/blob/main/GRIP_STREAM_TAPS.md)
and the coin stream UI in [grip-py-demo](https://github.com/owebeeone/grip-py-demo)
for a full example.

## Inspect a live Grip graph

`grok.get_graph_sanity_check()` returns a `GraphSanity` snapshot of the graph
nodes, including any that should have been reaped; it is useful in tests to
check that contexts and drips are released.

Importing `grip_core` or `grip_core.debug` requires no Qt installation. To
capture or export a snapshot without a desktop, use `GraphModel(grok).refresh()`
from `grip_core.debug`, then call the frame's `write_json(path)` method.

With the `debug` extra installed, this sample opens the viewer in its own
window:

```python
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from grip_core import GripRegistry, Grok, create_atom_value_tap
from grip_core.debug.qt import GripGraphView

app = QApplication([])
registry = GripRegistry()
count = registry.add("Count", 0)
grok = Grok(registry)
tap = create_atom_value_tap(count, initial=0)
grok.main_home_context.register_tap(tap)
visible_count = grok.query(count)

timer = QTimer()
timer.timeout.connect(lambda: tap.set(visible_count.get() + 1))
timer.start(1000)
view = GripGraphView(grok)
view.resize(900, 500)
view.show()
try:
    app.exec()
finally:
    timer.stop()
    grok.close()
```

When embedding in an existing Qt application, give the view a parent and use
the application's existing event loop. The viewer lists contexts, providers,
consumer values, and their relationships. It refreshes while visible and
marks changes between bounded value previews. **Dump Graph** exports the
frame shown in the viewer. Set `refresh_interval_ms=None` for manual refresh.

## Development

```bash
git clone https://github.com/owebeeone/grip-py.git
cd grip-py
uv sync
uv run --with pytest pytest -q
```
