"""Policy errors.

`InvariantTamperError` is deliberately loud rather than a silent fallback to the safe
value. A tenant, plan or operator that *tries* to disable a fabrication invariant has
already told us something worth surfacing — swallowing the attempt hides it.
"""

from __future__ import annotations


class PolicyError(Exception):
    """Base for every failure raised by this section."""


class InvariantTamperError(PolicyError):
    """An attempt to reach a platform invariant through a configuration path."""


class PackAuthoringError(PolicyError):
    """A policy pack could not be loaded: bad YAML, bad shape, or a sealed key."""


class MissingConsentError(PolicyError):
    """A project or person lacks the consent record its processing requires."""
