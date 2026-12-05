"""Shared base for this section's value objects.

Defined locally rather than reusing `pfs_contracts.domain.values.Frozen`, which is not part
of that package's exported surface. Same intent: planning output is data, never mutable
state, so a plan that passed `validate_static` cannot be edited into one that would not.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
