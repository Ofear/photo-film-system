"""PFS section S9: API, auth, entitlements and credits. See `docs/08 §3`.

Implements `openapi.yaml` and owns the money: tenants and users, an append-only credit ledger with
reserve / release / consume / refund semantics and its two balance folds, subscriptions, the
entitlement gate, the two human gates and signed URLs.

Three things about this section are decided elsewhere and are not open here:

* **Every attempt is metered** (`docs/06 §5.1`).
* **Full pass-through** — if the vendor billed us, the user is billed (`§5.2`). The one absorbed
  cost is a duplicate caused by our own stall-race on a `running` task.
* **The paywall** — upload, curation and storyboard are free; the first video second is paid, and
  free access ends exactly at Gate B (`§5.0`, and `entitlements.py` for the boundary as data).

It contains **no pipeline internals**: it never chooses a device, compiles a prompt or judges a
frame. Everything the pipeline produces arrives through a repository port (`repositories.py`).
"""

from .app import API_PREFIX, create_app
from .container import Container

__all__ = ["API_PREFIX", "Container", "create_app"]
