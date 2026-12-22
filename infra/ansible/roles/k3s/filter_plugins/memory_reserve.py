"""The node memory reserve as the kubelet's memory.available eviction threshold."""

from __future__ import annotations

from typing import Any

from ansible.errors import AnsibleFilterError

_SIGNAL = "memory.available"
_FACTOR = {"": 1, "k": 10**3, "M": 10**6, "G": 10**9, "T": 10**12, "P": 10**15, "E": 10**18,
           "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "Pi": 2**50, "Ei": 2**60}


def _bytes(threshold: str, total: int) -> float:
    """A threshold in bytes, a percent's of total. Its form is the schema's (cluster-vars.schema.json), held before any play runs."""
    number = threshold.rstrip("%KikMGTPE")
    return float(number) * {"%": total / 100, **_FACTOR}[threshold.removeprefix(number)]


def with_memory_reserve(eviction_hard: object, memtotal_mb: Any, percent: int | str) -> str:
    """eviction-hard with memory.available at least percent of the node's memory (the schema holds percent to 0-50)."""
    entries = [entry.strip() for entry in str(eviction_hard).split(",") if entry.strip()]
    reserve = int(percent)
    if reserve == 0:
        return ",".join(entries)
    try:
        total = int(memtotal_mb) * 2**20
    except (TypeError, ValueError):
        raise AnsibleFilterError(f"the node's memory (k3s_node_memtotal_mb, from ansible_facts['memtotal_mb']) is {memtotal_mb!r}") from None
    wanted = f"{_SIGNAL}<{reserve}%"
    for index, entry in enumerate(entries):
        signal, _, threshold = entry.partition("<")
        if signal.strip() != _SIGNAL:
            continue
        if _bytes(threshold.strip(), total) < _bytes(f"{reserve}%", total):
            entries[index] = wanted
        return ",".join(entries)
    return ",".join([*entries, wanted])


class FilterModule:
    def filters(self) -> dict:
        return {"with_memory_reserve": with_memory_reserve}
