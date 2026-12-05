"""Release checks run by Gearu against an isolated candidate checkout.

Builds the distributions, validates their metadata, runs the test suite against
the built wheel with published dependencies only, and smoke-tests fresh wheel and
sdist installations outside the checkout.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib

BUILD_PYTHON = "3.12"
PYTHONS = ('3.12', '3.13', '3.14', '3.15')
# PySide6 runs the Qt graph viewer test (offscreen) instead of skipping it.
TEST_REQUIREMENTS = ['pytest>=7', 'PySide6>=6.6,<7']
SMOKE = r"""
from importlib.resources import files
from grip_core import Grok, GripRegistry, create_atom_value_tap
assert files("grip_core").joinpath("py.typed").is_file(), "py.typed missing"
registry = GripRegistry()
count = registry.add("Count", 1)
grok = Grok(registry)
grok.main_home_context.register_tap(create_atom_value_tap(count, initial=5))
assert grok.query(count).get() == 5
grok.close()
"""


ROOT = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
DIST = ROOT / "build" / "release" / PROJECT["version"]


def run(command: list[str], *, cwd: Path = ROOT) -> None:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", QT_QPA_PLATFORM="offscreen")
    env.pop("PYTHONPATH", None)
    env.pop("VIRTUAL_ENV", None)
    print("Running:", " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, env=env, check=True)


def uv_run(python: str, requirements: list[str]) -> list[str]:
    """A fresh environment with published dependencies only (never sibling sources)."""
    command = ["uv", "run", "--isolated", "--no-project", "--no-sources", "--python", python]
    for links in filter(None, os.environ.get("RELEASE_CHECK_FIND_LINKS", "").split(os.pathsep)):
        command += ["--find-links", links]  # local pre-release validation only
    for requirement in requirements:
        command += ["--with", requirement]
    return command + ["python"]


def artifact(pattern: str) -> str:
    matches = sorted(DIST.glob(pattern))
    if len(matches) != 1:
        raise SystemExit(f"expected one {pattern} in {DIST}, found {matches}")
    return str(matches[0])


def main() -> None:
    shutil.rmtree(DIST, ignore_errors=True)
    run(uv_run(BUILD_PYTHON, ["build==1.6.1"]) + ["-m", "build", "--outdir", str(DIST)])
    wheel, sdist = artifact("*.whl"), artifact("*.tar.gz")
    run(uv_run(BUILD_PYTHON, ["twine==7.0.0"]) + ["-m", "twine", "check", "--strict", wheel, sdist])
    for python in PYTHONS:
        run(uv_run(python, [wheel, *TEST_REQUIREMENTS]) + ["-m", "pytest", "-q", "-p", "no:cacheprovider"])
    with tempfile.TemporaryDirectory() as outside:
        for distribution in (wheel, sdist):
            run(uv_run(BUILD_PYTHON, [distribution]) + ["-I", "-c", SMOKE], cwd=Path(outside))
    print(f"{PROJECT['name']} {PROJECT['version']}: release checks passed")


if __name__ == "__main__":
    main()
