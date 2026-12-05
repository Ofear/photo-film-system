# CCR — `PlatformInvariants` class attributes are writable

**Filed by:** S11 · Policy & Safety
**Contract:** `src/pfs_contracts/domain/policy.py::PlatformInvariants`
**Status:** **RESOLVED** by S1 (57ca14f) — `PlatformInvariants` sealed with a metaclass; writes and deletes raise `TypeError`.

## What's wrong

The docstring says *"Deliberately a plain class with class-level constants rather than a
model: there must be no constructor through which these can be set to False."* Removing the
constructor closes one door, but a plain class's attributes stay writable:

```python
PlatformInvariants.NEVER_FABRICATE_SPEECH = False   # succeeds today
PlatformInvariants.as_dict()["never_fabricate_speech"]  # -> False
```

Any section that enforces by reading `PlatformInvariants.NEVER_FABRICATE_SPEECH` or
`as_dict()` inherits that hole, and `as_dict()` is the natural thing for an API response or
an admin screen to call.

## Minimal change

Make the class un-writable rather than merely un-constructable — a metaclass with
`__setattr__` raising, or an `enum.Enum`/`Final` module-level `MappingProxyType`. Either is
additive: readers keep working, writers start failing.

## Affected

Anyone reading `PlatformInvariants` for enforcement rather than display: S9 (surfacing
policy), S12 (reporting it), S11.

## What S11 is doing meanwhile

`pfs_policy.invariants` never reads this class. The five enforced values are literals in a
`MappingProxyType` in that module, and
`tests/policy/test_invariants_cannot_be_disabled.py::test_mutating_the_contract_class_does_not_weaken_enforcement`
monkeypatches both fabrication attributes to `False` and asserts the gates still fire.
