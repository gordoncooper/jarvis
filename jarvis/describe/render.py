"""jarvis describe's text: any view's model as a header, then a table of its items or one Field value line per key."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

# A Kubernetes quantity's suffix, in bytes.
_BYTES = {"": 1, "k": 10**3, "M": 10**6, "G": 10**9, "T": 10**12, "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40}


def _label(key: str) -> str:
    return key.replace("_", " ")


def _inline(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, dict):
        return ", ".join(f"{key} {_inline(each)}" for key, each in value.items()) or "none"
    if isinstance(value, list):
        return ", ".join(map(_inline, value)) or "none"
    return str(value)


def _value(key: str, value: Any) -> Any:
    """A value as text gives it: memory in GiB, from the quantity --json keeps."""
    found = re.fullmatch(r"(\d+(?:\.\d+)?)(|[kMGT]|[KMGT]i)", str(value)) if key == "memory" else None
    return f"{float(found[1]) * _BYTES[found[2]] / 2**30:.1f} GiB" if found else value


def _rows(value: Any) -> bool:
    """Whether value is a list of mappings, each a line named by its first value."""
    return isinstance(value, list) and bool(value) and all(isinstance(each, dict) for each in value)


def _row(mapping: dict[str, Any]) -> str:
    (_, first), *rest = mapping.items()
    return " · ".join([_inline(first), *(f"{_label(key)} {_inline(each)}" for key, each in rest)])


def _cell(value: Any) -> str:
    """A table's cell: a list of mappings counted."""
    return str(len(value)) if _rows(value) else _inline(value)


def _lines(value: Any) -> list[str]:
    if isinstance(value, dict) and value:
        return [f"{_label(key)} {_inline(each)}" for key, each in value.items()]
    return list(map(_row, value)) if _rows(value) else [_inline(value)]


def _fields(fields: dict[str, Any]) -> list[str]:
    width = max(map(len, fields), default=0) + 2
    return [f"{_label(key).capitalize() if at == 0 else '':<{width}}{text}"
            for key, value in fields.items() for at, text in enumerate(_lines(_value(key, value)))]


def _table(found: dict[str, dict[str, Any]], columns: tuple[str, ...], cells: dict[str, Callable[[Any], Any]]) -> list[str]:
    rows = [["NAME", *(_label(column).upper() for column in columns)]]
    rows += [[name, *(_cell(cells.get(column, lambda value, column=column: _value(column, value))(item.get(column)))
                      for column in columns)] for name, item in found.items()]
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    return ["  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip() for row in rows]


def text(model: dict[str, Any], subject: str | None = None, columns: tuple[str, ...] = (),
         cells: dict[str, Callable[[Any], Any]] | None = None) -> str:
    """The brief's fields; or the subject's items, as a table when columns are given, else its one item's fields."""
    body = {key: value for key, value in model.items() if key not in ("env", "read_at", "sources")}
    head, sources = [model["env"], f"read {model['read_at']}"], {"sources": model["sources"]}
    if subject is None:
        lines = _fields({**body, **sources})
    elif columns:
        lines = [*(_table(body[subject], columns, cells or {}) if body[subject] else []), *_fields(sources)]
    else:
        head = [*body[subject], *head]
        lines = _fields({**next(iter(body[subject].values()), {}), **sources})
    return "\n".join([" · ".join(head), *lines])
