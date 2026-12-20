"""Whether Flux has applied what its sources hold, read from Flux's own status."""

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


def unfetched(item: dict, sources: dict[tuple[str, str, str], dict], env: str) -> str | None:
    """The repository Flux can't fetch for a Kustomization, its source or one that includes, in Flux's own words, or None."""
    named, source = _source(item, sources)
    metadata, spec = ((source or {}).get(key) or {} for key in ("metadata", "spec"))
    included = [str((include.get("repository") or {}).get("name")) for include in spec.get("include") or []]
    found = [(named, source), *((f"GitRepository/{name}", sources.get(("GitRepository", str(metadata.get("namespace")), name)))
                                for name in included)]  # fmt: skip
    for name, repository in found:
        conditions = ((repository or {}).get("status") or {}).get("conditions") or []
        failed = next((c for c in conditions if c.get("type") == "FetchFailed" and c.get("status") == "True"), None)
        if repository and failed:
            # Only an env's own repository is read over ssh, with the deploy key jarvis init printed; one fetched before has had it.
            hint = ("; is the deploy key jarvis printed on the repository? Flux goes on once it is. If the key is lost,"
                    f" jarvis secrets --env {env} --rotate deploy-key makes a new one"
                    if str((repository.get("spec") or {}).get("url")).startswith("ssh://")
                    and not (repository.get("status") or {}).get("artifact") else "")  # fmt: skip
            return f"{name} can't be fetched: {' '.join(str(failed.get('message')).split())}{hint}"
    return None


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
    """Why item is not Ready for its spec or (with sources) not at its source's current revision; None when it is."""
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


# A new core tag reaches the root GitRepository as a new included artifact at the same revision, which its
# Kustomizations apply only at their next interval, reading Ready until then (status.history: Flux 2.7 and later).
def _unapplied(item: dict, sources: dict[tuple[str, str, str], dict]) -> str | None:
    """Why a Kustomization at its source's revision last reconciled before the source archived its artifact, or None."""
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
    """Why item (any Flux object) is not current, or None; a Kustomization or an including GitRepository needs sources."""
    if why := _behind(item, sources):
        return why
    if item.get("kind") != "Kustomization" or sources is None:
        return None
    return _unapplied(item, sources)


def following(source: dict | None) -> str:
    """The ref a GitRepository follows, by its name."""
    return str(((((source or {}).get("spec") or {}).get("ref")) or {}).get("name") or "")


def followed(root: dict | None, flux_git_ref: str) -> str | None:
    """The ref the env's root source follows, beside flux_git_ref, when it is another (a work branch's); None when it isn't."""
    ref = following(root)
    return f"{ref}, not flux_git_ref {flux_git_ref}" if ref and ref != flux_git_ref else None


def due(item: dict, sources: dict[tuple[str, str, str], dict]) -> str | None:
    """When the artifact a Kustomization, current but for it, waits on was archived (Flux applies it when asked); else None."""
    if item.get("kind") != "Kustomization" or _behind(item, sources) or not _unapplied(item, sources):
        return None
    _named, source = _source(item, sources)
    # Its time, not its digest: a new archive of the same content has the same digest.
    return str((((source or {}).get("status") or {}).get("artifact") or {}).get("lastUpdateTime"))
