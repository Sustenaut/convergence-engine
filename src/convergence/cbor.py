"""Just enough CBOR (RFC 8949) to read a publet object the engine is asked to sign.

publet objects are deterministic CBOR: maps, arrays, text and byte strings, unsigned and
negative integers, and the simple values false, true and null, with text map keys, each
once. Nothing else is read, and anything else (a tag, a float, an indefinite length, a
map key that is not text or comes twice, bytes left over) is `NotCbor`, as publet-core's
canonical form rejects it too (publet's vectors/canonical): the engine signs no object it
cannot read. Shortest integers, sorted keys and NFC text are publet's to enforce.
"""

from __future__ import annotations

from typing import Any

DEPTH = 64  # deeper than any publet object nests


class NotCbor(ValueError):
    """Bytes that are not the CBOR this module reads."""


def loads(data: bytes) -> Any:
    """The one value `data` holds."""
    value, end = _item(data, 0, 0)
    if end != len(data):
        raise NotCbor("bytes after the value")
    return value


def _head(data: bytes, at: int) -> tuple[int, int, int]:
    if at >= len(data):
        raise NotCbor("ends early")
    first = data[at]
    major, info = first >> 5, first & 0x1F
    if info < 24:
        return major, info, at + 1
    size = {24: 1, 25: 2, 26: 4, 27: 8}.get(info)
    if size is None or at + 1 + size > len(data):
        raise NotCbor("a length this module does not read")
    return major, int.from_bytes(data[at + 1:at + 1 + size], "big"), at + 1 + size


def _item(data: bytes, at: int, depth: int) -> tuple[Any, int]:
    if depth > DEPTH:
        raise NotCbor("nested too deep")
    first = data[at] if at < len(data) else None
    if first in (0xF4, 0xF5, 0xF6):
        return {0xF4: False, 0xF5: True, 0xF6: None}[first], at + 1
    major, arg, at = _head(data, at)
    if major == 0:
        return arg, at
    if major == 1:
        return -1 - arg, at
    if major in (2, 3):
        if at + arg > len(data):
            raise NotCbor("a string runs past the end")
        raw = data[at:at + arg]
        if major == 2:
            return raw, at + arg
        try:
            return raw.decode("utf-8"), at + arg
        except UnicodeDecodeError:
            raise NotCbor("text that is not UTF-8") from None
    if major == 4:
        items = []
        for _ in range(arg):
            item, at = _item(data, at, depth + 1)
            items.append(item)
        return items, at
    if major == 5:
        found: dict[Any, Any] = {}
        for _ in range(arg):
            key, at = _item(data, at, depth + 1)
            if not isinstance(key, str):
                raise NotCbor("a map key that is not text")
            if key in found:
                raise NotCbor("a map key twice")
            found[key], at = _item(data, at, depth + 1)
        return found, at
    raise NotCbor(f"major type {major}")
