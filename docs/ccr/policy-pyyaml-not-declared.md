# CCR — `pyyaml` is used but not declared

**Filed by:** S11 · Policy & Safety
**File:** `pyproject.toml` (not S11's to edit; `docs/08 §2`)
**Status:** **RESOLVED** by S1 (57ca14f) — `pyyaml>=6.0` added to the `sections` extra.

## What's wrong

Policy packs are YAML-authored (`docs/05 §1` shows the pack as YAML, and the S11 brief
requires it), so `src/pfs_policy/packs.py` imports `yaml`. `pyproject.toml` declares
`pydantic` in `dependencies` and a `sections` extra for per-section runtime deps
(`fastapi`, `httpx`, `pillow`, `numpy`, `opentelemetry-*`) — `pyyaml` is in neither.

It passes here only because `pyyaml` 6.0.3 is already present in `.venv`
(`.venv/bin/python -c "import yaml; print(yaml.__version__)"` → `6.0.3`, pulled in
transitively). A fresh `uv pip install -e ".[dev]"` would fail to import `pfs_policy`.

## Minimal change

Add `"pyyaml>=6.0",  # S11 policy packs` to the `sections` extra, next to the other
per-section runtime deps. Purely additive.

## Affected

S11 at import time; CI and any clean environment.

## What S11 is doing meanwhile

Nothing — no local workaround is appropriate. Hand-rolling a YAML subset to dodge the
dependency would be worse than the dependency. The section is clean on this machine and this
CCR records why it might not be on another.
