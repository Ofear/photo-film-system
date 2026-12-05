# CCR — the two banned devices' families are not `DeviceFamily` members

- **Filed by:** S4 (Story & Planning)
- **Affects:** `src/pfs_contracts/domain/enums.py::DeviceFamily`, docs/02 §5 vs §7
- **Severity:** cosmetic. S4 has a clean local workaround.
- **Status:** **RESOLVED** by S1 (2add13c) — option (a): `PARTICLE`/`EFFECT` added to `DeviceFamily` plus `BANNED_DEVICE_FAMILIES`, and V1 now rejects them by name. `Device.family` can drop the `| None`.

## What's wrong

docs/02 §5's device table gives every device a family, including the two banned rows:

| Device | Family |
|---|---|
| ~~Confetti / particles~~ | `PARTICLE` |
| ~~Light bloom~~ | `EFFECT` |

Neither `PARTICLE` nor `EFFECT` is a member of `DeviceFamily` in §7. `OccluderKind` does keep
`PARTICLE` and `LIGHT` — deliberately, so V1 can reject them by name rather than silently — but
the family column has no equivalent.

## Why it matters

S4 owns the device library as data and keeps the two banned rows in it for the same reason
`OccluderKind` keeps their occluders: a selector should reject them *explicitly*. A row that
cannot be spelled cannot be rejected by name, so `Device.family` is typed `DeviceFamily | None`
and `None` silently means "banned". That is one more invariant held by convention rather than by
the type.

## Minimal change

Either (a) add `PARTICLE = "particle"` and `EFFECT = "effect"` to `DeviceFamily`, documented as
never selectable — mirroring what `OccluderKind` already does; or (b) amend docs/02 §5 to leave
the family cell of the two banned rows empty, making the current shape intentional rather than a
mismatch. Both are additive.

## What S4 changed

The `DeviceFamily | None` workaround and the per-row `banned: bool` flag are both gone.
`Device.family` is a plain `DeviceFamily`, the two banned rows carry `PARTICLE` and `EFFECT`, and
`Device.banned` is now a property derived from `BANNED_DEVICE_FAMILIES` — so a row cannot
disagree with the contract about what is selectable. Pinned by
`test_banned_devices_carry_the_contracts_banned_families` and
`test_no_selectable_device_is_in_a_banned_family`.
