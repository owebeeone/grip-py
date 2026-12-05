# AGENTS

## Scope
This file defines repository-specific coding instructions for `grip-py`.

## Design Rules
- Prefer `@dataclass` for classes that primarily hold state.
- When a class is not a good dataclass candidate (for example, protocol classes or classes requiring highly custom initialization/slots behavior), keep it as a normal class and document that choice in code review notes or PR description.
- Keep type annotations complete and precise so IDE inference remains strong.

## Paths in version control
- Do not store absolute filesystem paths in any committed file; use paths relative to the root of this repository (`grip-py`). If a path would cross into the parent GWZ workspace or another repository, name that repository and use a path relative to its root instead of embedding machine-specific prefixes.

## Development Process (TDD)
Use a strict red/green/refactor workflow for all behavior changes.

1. Red: Add or update tests first to express the expected behavior, then run the smallest relevant test target and confirm it fails.
2. Green: Implement the minimal code change required to make the failing test pass.
3. Refactor: Improve structure/readability while preserving behavior.
4. Verify targeted scope: Re-run the focused test subset.
5. Verify full regression: Run the full test suite before finalizing.

## Test Commands
- Focused tests: `uv run --with pytest --with pytest-cov pytest <test-path> -q`
- Full suite: `uv run --with pytest --with pytest-cov pytest -q`

<!-- gearu:agents:start -->
## Releases

- This repository uses [Gearu](https://owebeeone.github.io/gearu/) for release
  preparation.
- Read `RELEASE.md` before planning or performing a release.
- `gearu plan VERSION` and `gearu plan --bump LEVEL` are read-only. Do not run
  `gearu release`, push a release tag, or create a GitHub Release unless the
  user explicitly requests it.
- Never move or reuse a release tag. Correct released content with a new version.
- Never publish directly to PyPI, crates.io, or npm from a local checkout.
  Registry publication belongs in the repository's release workflow.
<!-- gearu:agents:end -->
