"""Whether Flux has applied what its sources hold, read from Flux's own status.

A Ready condition can be left over from an older spec or an older artifact. kustomize-controller
reconciles at once on a new generation or a new source revision. But the root GitRepository's
revision is the instance commit, and a new core tag reaches it as a new included artifact with the
same revision: its Kustomizations apply that on their next interval, and read Ready until then.
So a Kustomization is current only once it has also reconciled since its source's artifact was
archived (status.history, kept by Flux 2.7 and later). And the root source is current only once it
holds what each source it includes has now (status.includedArtifacts against each one's artifact):
right after core moves, the root's artifact still holds the old core until its next interval.
"""

from __future__ import annotations

from datetime import datetime

SOURCES = "gitrepositories.source.toolkit.fluxcd.io,ocirepositories.source.toolkit.fluxcd.io"
# The annotation that asks a Flux object to reconcile now (what flux reconcile sets).
REQUESTED_AT = "reconcile.fluxcd.io/requestedAt"


def _time(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def source_index(items: list[dict]) -> dict[tuple[str, str, str], dict]:
    """Sources by (kind, namespace, name), from kubectl's list of gitrepositories and ocirepositories."""
    index = {}
    for item in items:
        metadata = item.get("metadata") or {}
        index[(str(item.get("kind")), str(metadata.get("namespace")), str(metadata.get("name")))] = item
    return index


def _source(item: dict, sources: dict[tuple[str, str, str], dict]) -> tuple[str, dict | None]:
    """A Kustomization's source, named as Kind/name, and its listing (None when it is not listed)."""
    ref = (item.get("spec") or {}).get("sourceRef") or {}
    kind, name = str(ref.get("kind")), str(ref.get("name"))
    namespace = str(ref.get("namespace") or (item.get("metadata") or {}).get("namespace"))
    return f"{kind}/{name}", sources.get((kind, namespace, name))


def _includes(item: dict, sources: dict[tuple[str, str, str], dict]) -> str | None:
    """Why a GitRepository does not hold what each repository it includes has now, or None."""
    namespace = str((item.get("metadata") or {}).get("namespace"))
    held = ((item.get("status") or {}).get("includedArtifacts")) or []
    for position, include in enumerate((item.get("spec") or {}).get("include") or []):
        name = str((include.get("repository") or {}).get("name"))
        included = sources.get(("GitRepository", namespace, name))
        if included is None:
            return f"its include {name} is not listed"
        if why := lag(included, sources):
            return f"its include {name} is not current: {why}"
        now = (included.get("status") or {}).get("artifact") or {}
        artifact = held[position] if position < len(held) else {}
        if (artifact.get("revision"), artifact.get("digest")) != (now.get("revision"), now.get("digest")):
            return f"has not included {name}'s artifact {now.get('revision')} yet"
    return None


def _behind(item: dict, sources: dict[tuple[str, str, str], dict] | None) -> str | None:
    """Why item is not Ready for its spec, or (with sources) why it or its source is not at its
    source's current artifact's revision; None when it is."""
    metadata = item.get("metadata") or {}
    status = item.get("status") or {}
    ready = next((c for c in status.get("conditions") or [] if c.get("type") == "Ready"), {})
    if ready.get("status") != "True":
        return str(ready.get("message") or "no Ready condition yet")
    if status.get("observedGeneration") != metadata.get("generation"):
        return "Ready for an older spec; reconciling"
    if sources is None:
        return None
    if item.get("kind") == "GitRepository":
        return _includes(item, sources)
    if item.get("kind") != "Kustomization":
        return None
    named, source = _source(item, sources)
    if source is None:
        return f"its source {named} is not listed"
    if why := lag(source, sources):
        return f"its source {named} is not current: {why}"
    artifact = (source.get("status") or {}).get("artifact") or {}
    if status.get("lastAppliedRevision") != artifact.get("revision"):
        return f"has not applied {named.split('/')[1]}'s revision {artifact.get('revision')}"
    return None


def _unapplied(item: dict, sources: dict[tuple[str, str, str], dict]) -> str | None:
    """Why a Kustomization at its source's revision has not applied the source's current artifact
    (it last reconciled before the source archived it), or None."""
    named, source = _source(item, sources)
    artifact = ((source or {}).get("status") or {}).get("artifact") or {}
    reconciled = [_time(snapshot.get("lastReconciled")) for snapshot in (item.get("status") or {}).get("history") or []]
    last, archived = max((t for t in reconciled if t), default=None), _time(artifact.get("lastUpdateTime"))
    if last is None or archived is None or last < archived:
        interval = (item.get("spec") or {}).get("interval")
        archived_at = artifact.get("lastUpdateTime")
        return f"has not applied {named.split('/')[1]}'s artifact of {archived_at} yet (it reconciles every {interval})"
    return None


def lag(item: dict, sources: dict[tuple[str, str, str], dict] | None = None) -> str | None:
    """Why item (any Flux object) is not current, or None when it is. sources, from source_index,
    is needed for a Kustomization (it must be at its current source's artifact and have reconciled
    since) and for a GitRepository that includes others (it must hold what each has now)."""
    if why := _behind(item, sources):
        return why
    if item.get("kind") != "Kustomization" or sources is None:
        return None
    return _unapplied(item, sources)


def due(item: dict, sources: dict[tuple[str, str, str], dict]) -> str | None:
    """For a Kustomization current but for an artifact its source archived since it last
    reconciled, which Flux applies at its next interval or at once when asked: when that artifact
    was archived (a new archive of the same content has the same digest). None otherwise."""
    if item.get("kind") != "Kustomization" or _behind(item, sources) or not _unapplied(item, sources):
        return None
    _named, source = _source(item, sources)
    return str((((source or {}).get("status") or {}).get("artifact") or {}).get("lastUpdateTime"))
