"""Dataclass <-> `jsonb` for the nested structures the projection tables hold whole.

`0005` gives a real column to everything the API filters, sorts or counts on, and `jsonb` to the
nested lists it only ever fetches whole — a storyboard's clips, a job's clip statuses, a photo's
policy flags. Those need a codec, and it has to be the *typed* kind: `dataclasses.asdict` gets a
record out, and nothing in the standard library gets one back in.

Decoding is driven by the annotations, not by guessing from the data. That is the whole point. A
`ClipStatusRecord` read back with `status="accepted"` as a plain string would compare equal in most
assertions and then fail on `clip.status is ClipRunStatus.ACCEPTED` — an identity check the jobs
router uses to decide whether a paused film may resume (`routers/jobs.py`). A codec that returns
"nearly the record" is the kind of fake this repo bans.
"""

from __future__ import annotations

import types
from dataclasses import MISSING, fields, is_dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Union, get_args, get_origin, get_type_hints

from pydantic import BaseModel

#: `get_type_hints` walks a module's globals on every call and these classes never change, so the
#: resolved hints are cached per class.
_HINTS: dict[type, dict[str, Any]] = {}


def _hints(cls: type) -> dict[str, Any]:
    cached = _HINTS.get(cls)
    if cached is None:
        cached = get_type_hints(cls)
        _HINTS[cls] = cached
    return cached


def encode(value: Any) -> Any:
    """A record as JSON-compatible data. Enums become their values, dataclasses become objects."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: encode(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [encode(v) for v in value]
    if isinstance(value, dict):
        return {str(k): encode(v) for k, v in value.items()}
    raise TypeError(f"no jsonb encoding for {type(value).__name__}")


def decode(annotation: Any, data: Any) -> Any:
    """`data` back into `annotation`. Raises rather than guessing on an unknown shape."""
    origin = get_origin(annotation)

    if origin is Union or origin is types.UnionType:
        args = [a for a in get_args(annotation) if a is not type(None)]
        if data is None:
            return None
        if len(args) != 1:
            raise TypeError(f"cannot decode into the union {annotation!r} without a discriminator")
        return decode(args[0], data)

    if origin in (list, tuple, set, frozenset):
        (item,) = get_args(annotation) or (Any,)
        decoded = [decode(item, v) for v in (data or [])]
        return decoded if origin is list else origin(decoded)

    if origin is dict:
        _, value_type = get_args(annotation) or (str, Any)
        return {k: decode(value_type, v) for k, v in (data or {}).items()}

    if annotation is Any or data is None:
        return data

    if isinstance(annotation, type):
        if issubclass(annotation, Enum):
            return annotation(data)
        if issubclass(annotation, BaseModel):
            return annotation.model_validate(data)
        if annotation is datetime:
            return datetime.fromisoformat(data)
        if annotation is bool:
            return bool(data)
        if is_dataclass(annotation):
            return decode_record(annotation, data)

    return data


def decode_record[T](cls: type[T], data: dict[str, Any]) -> T:
    """One dataclass from a JSON object.

    Fields absent from `data` fall back to their declared default. That is not laxity: `0005` is
    additive and forward-only, so a row written before a field existed is exactly the case this
    has to survive — and the alternative is a `TypeError` on read for every historical row.
    """
    hints = _hints(cls)
    kwargs: dict[str, Any] = {}
    for field in fields(cls):  # type: ignore[arg-type]
        if field.name in data:
            kwargs[field.name] = decode(hints[field.name], data[field.name])
        elif field.default is MISSING and field.default_factory is MISSING:
            raise ValueError(
                f"{cls.__name__} row is missing {field.name!r}, which has no default"
            )
    return cls(**kwargs)


def encode_list(values: Any) -> list[Any]:
    """`encode` for a list, named so a call site reads as what it stores."""
    return [encode(v) for v in values]


def decode_list[T](cls: type[T], rows: Any) -> list[T]:
    return [decode_record(cls, row) for row in (rows or [])]
