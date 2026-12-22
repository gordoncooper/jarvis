"""The gpu feature's subject in jarvis describe (its row in jarvis/features/__init__.py): each card the cluster's nodes publish."""

from __future__ import annotations

from jarvis.describe.run import Context, View
from jarvis.env.runtime import EnvError
from jarvis.features.gpu import verify as _gpu
from jarvis.verify.common import CheckError, items

KINDS = "resourceslices.resource.k8s.io,resourceclaims.resource.k8s.io"
COLUMNS = ("card", "memory", "driver", "held_by")


def gpus(ctx: Context) -> View:
    """Each GPU from NVIDIA's driver: its node, name, memory and driver, and the namespace whose claim holds it."""
    if not ctx.objects:
        return View("gpus", {}, COLUMNS, {})
    try:
        found = items(ctx.kubectl(["get", KINDS, "-A", "-o", "json"]), "read the GPUs")
    except (CheckError, EnvError) as exc:
        return View("gpus", {}, COLUMNS, {}, {"gpus": str(exc)})
    held = {(result.get("pool"), result.get("device")): (claim.get("metadata") or {}).get("namespace")
            for claim in found if claim.get("kind") == "ResourceClaim"
            for result in (((claim.get("status") or {}).get("allocation") or {}).get("devices") or {}).get("results") or []
            if result.get("driver") == _gpu.DRIVER}
    slices = [each for each in found if each.get("kind") == "ResourceSlice"]
    cards = {name: {key: card[key] for key in ("node", "card", "memory", "driver")} | {"held_by": held.get((card["pool"], card["device"]))}
             for name, card in _gpu.cards(slices).items()}
    brief = {"gpus": {"total": len(cards), "held": sum(card["held_by"] is not None for card in cards.values())}} if cards else {}
    return View("gpus", brief, COLUMNS, cards, {"gpus": "ok"})
