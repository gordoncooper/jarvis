"""jarvis app remove (jarvis/features/app_hosting/remove.py), against a stubbed kubectl."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from jarvis.features.app_hosting import remove
from jarvis.features.app_hosting import render as _render
from support import REPO_ROOT, _kustomize_build, completed, yaml_docs

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
LINE = "kubectl --kubeconfig k"
NOT_FOUND = 'Error from server (NotFound): {} "{}" not found'
_FLUX_SYSTEM = {("serviceaccount", "app-notes"), ("gitrepositories.source.toolkit.fluxcd.io", "app-notes"),
                ("gitrepositories.source.toolkit.fluxcd.io", "app-notes-file")}  # fmt: skip


def _pvc(name: str, **annotations: str) -> dict:
    return {"metadata": {"namespace": "app-notes", "name": name, "annotations": annotations}, "spec": {"volumeName": f"pv-{name}"}}


def _source(name: str, **status: str) -> dict:
    return {"metadata": {"namespace": "app-notes", "name": name, "creationTimestamp": "2026-12-11T11:00:00Z"}, "status": status}


FRESH = {"lastSyncTime": "2026-12-11T02:00:00Z", "nextSyncTime": "2026-12-12T02:00:00Z", "lastSyncDuration": "30s"}
STALE = {"lastSyncTime": "2026-12-08T02:00:00Z", "nextSyncTime": "2026-12-09T02:00:00Z", "lastSyncDuration": "30s"}


# A restore of app-notes that stopped partway, its claim paused.
_RECORD = {"metadata": {"labels": {"restore.jarvis.io/namespace": "app-notes"}}, "data": {
    "format": "1", "started": "2026-12-11T09:00:00Z", "host": "laptop", "command": "--namespace app-notes"}}  # fmt: skip


class Cluster:
    """app-notes as Flux leaves it once the env drops notes, unless a case says otherwise."""

    def __init__(self, *, app: bool = False, namespace: bool | str = True, pvcs: list | None = None,
                 sources: list[dict] | None = None, flux_system: set | None = None, secret: bool = True,
                 record: bool = False) -> None:
        self.app, self.namespace, self.record = app, namespace, record
        self.pvcs = [_pvc("data")] if pvcs is None else pvcs
        self.sources = [_source("data", **FRESH)] if sources is None else sources
        self.objects = {*(_FLUX_SYSTEM if flux_system is None else flux_system),
                        *({("secret", "backups-restic-app-notes")} if secret else set())}
        self.calls: list[list[str]] = []

    def kubectl(self, args, input=None):
        argv = list(args)
        self.calls.append(argv)
        verb, kind = argv[0], argv[1]
        if argv[:2] == ["get", "apps.hosting.jarvis.io"]:
            return completed(argv, "app.hosting.jarvis.io/notes\n") if self.app else _missing(argv, "apps.hosting.jarvis.io")
        if argv[:2] == ["get", "namespace"]:
            # A run cut short takes the label off a namespace already going.
            meta = {"terminating": {"deletionTimestamp": "2026-12-11T11:59:00Z"}, "unlabelled": {}}.get(
                str(self.namespace), {"labels": {"hosting.jarvis.io/app": "notes"}})
            return completed(argv, {"metadata": {"name": "app-notes", **meta}}) if self.namespace else _missing(argv, "namespaces")
        if argv == ["get", "configmap", "jarvis-restore-app-notes", "-n", "kube-system", "-o", "json"]:
            return completed(argv, _RECORD) if self.record else _missing(argv, "configmaps")
        if verb == "get" and kind in ("pvc", "replicationsource"):
            return completed(argv, {"items": self.pvcs if kind == "pvc" else self.sources})
        if verb == "delete" and "--ignore-not-found" in argv:
            names = argv[4:argv.index("--ignore-not-found")]
            found = [name for name in names if (kind, name) in self.objects]
            self.objects -= {(kind, name) for name in found}
            return completed(argv, "".join(f"{_NAMED[kind]}/{name}\n" for name in found))
        if verb in ("delete", "label", "wait"):
            return completed(argv)
        raise AssertionError(argv)


# How kubectl delete -o name names each kind.
_NAMED = {"serviceaccount": "serviceaccount", "secret": "secret",
          "gitrepositories.source.toolkit.fluxcd.io": "gitrepository.source.toolkit.fluxcd.io",
          "ocirepositories.source.toolkit.fluxcd.io": "ocirepository.source.toolkit.fluxcd.io"}


def _missing(argv: list[str], kind: str):
    return completed(argv, returncode=1, stderr=NOT_FOUND.format(kind, argv[2]))


def _changes(cluster: Cluster) -> list[list[str]]:
    return [call for call in cluster.calls if call[0] != "get"]


def _env(tmp_path: Path, apps: dict) -> Path:
    env_dir = tmp_path / "envs" / "lab"
    (env_dir / "values").mkdir(parents=True, exist_ok=True)
    (env_dir / "values" / "apps.yaml").write_text(yaml.safe_dump({"repository": "https://example.invalid/o/apps", "apps": apps}),
                                                  encoding="utf-8")
    return env_dir


def _run(tmp_path: Path, cluster: Cluster, *, force: bool = False, apps: dict | None = None) -> list[str]:
    said: list[str] = []
    remove.run(cluster.kubectl, said.append, env_dir=_env(tmp_path, apps or {"hello-web": {"version": "v0.3.0"}}), name="notes",
               force=force, now=NOW, kubectl_line=LINE)
    return said


_REMOVES = [
    ["delete", "namespace", "app-notes", "--wait=false"],
    ["label", "namespace", "app-notes", "hosting.jarvis.io/app-"],
    ["delete", "serviceaccount", "-n", "flux-system", "app-notes", "--ignore-not-found", "-o", "name"],
    ["delete", "gitrepositories.source.toolkit.fluxcd.io", "-n", "flux-system", "app-notes", "app-notes-file", "--ignore-not-found",
     "-o", "name"],
    ["delete", "ocirepositories.source.toolkit.fluxcd.io", "-n", "flux-system", "app-notes", "--ignore-not-found", "-o", "name"],
    ["delete", "secret", "-n", "platform-backups", "backups-restic-app-notes", "--ignore-not-found", "-o", "name"],
    ["wait", "--for=delete", "namespace/app-notes", "--timeout=5m"],
]
_SAID = ["DELETE namespace app-notes, its volumes with it", "DELETE flux-system/serviceaccount/app-notes",
         "DELETE flux-system/gitrepository.source.toolkit.fluxcd.io/app-notes",
         "DELETE flux-system/gitrepository.source.toolkit.fluxcd.io/app-notes-file",
         "DELETE platform-backups/secret/backups-restic-app-notes", "PASS notes removed; its backups stay"]
_KEEP = "Its data goes with app-notes: to keep it, list notes again and back it up (docs/add-a-hosted-app.md, Retire an app), or add --force"


@pytest.mark.parametrize(
    ("cluster", "force"),
    [
        pytest.param(Cluster(), False, id="fresh-backup"),
        pytest.param(Cluster(pvcs=[]), False, id="no-volume"),
        pytest.param(Cluster(pvcs=[_pvc("cache", backup="none"), {**_pvc("new"), "spec": {}}], sources=[]), False, id="only-unbacked-volumes"),
        pytest.param(Cluster(sources=[]), True, id="forced-without-backup"),
        pytest.param(Cluster(record=True), True, id="forced-over-a-stopped-restore"),
        pytest.param(Cluster(sources=[_source("data", **STALE)]), True, id="forced-stale"),
        pytest.param(Cluster(namespace="terminating", sources=[]), False, id="namespace-already-going"),
    ],
)  # fmt: skip
def test_a_dropped_app_goes_with_its_namespace_account_sources_and_credential(tmp_path: Path, cluster: Cluster,
                                                                              force: bool) -> None:
    """remove leaves something an unlisted app left, or deletes its backups."""
    assert _run(tmp_path, cluster, force=force) == _SAID
    assert _changes(cluster) == _REMOVES


def test_the_credential_the_env_still_seals_stays_with_the_backups(tmp_path: Path) -> None:
    """remove deletes the credential that opens the app's backups while the env still seals it, or doesn't name its file."""
    sealed = tmp_path / "envs/lab/secrets/app-notes/backups-restic-app-notes.sops.yaml"
    sealed.parent.mkdir(parents=True)
    sealed.write_text("sops: {}\n", encoding="utf-8")
    cluster = Cluster()
    credential = ("secret", "backups-restic-app-notes")
    assert _run(tmp_path, cluster) == [
        *(line for line in _SAID[:-1] if "/secret/" not in line),
        "PASS notes removed; its backups stay, and envs/lab/secrets/app-notes/backups-restic-app-notes.sops.yaml opens them"]
    assert (_changes(cluster), cluster.objects) == ([call for call in _REMOVES if call[1] != "secret"], {credential})


@pytest.mark.parametrize(
    ("cluster", "apps", "message"),
    [
        pytest.param(Cluster(), {"notes": {"version": "v0.3.0"}}, "values/apps.yaml lists notes: take its entry out, run jarvis"
                     " render, commit and push, then run this again", id="still-listed"),
        pytest.param(Cluster(), {"notes": "v0.3.0"}, "values/apps.yaml: expected one entry per app under apps, <app>: {version: v<x.y.z>}",
                     id="unreadable-list"),
        pytest.param(Cluster(), {"hello-web": {"version": "v0.4.0", "grants": ["internet", "provide files notes:http"]},
                                 "photos": {"version": "v0.1.0", "grants": ["provide nas 10.200.0.10/32 445/TCP", "provide db notes-db:sql"]}},
                     "values/apps.yaml still provides another app's need from notes: hello-web (provide files notes:http). Take each line"
                     " out, run jarvis render, commit and push, then run this again", id="still-providing"),
        pytest.param(Cluster(app=True), None, "App app-notes/notes still exists: once Flux applies the push that took notes out,"
                     " it goes; run this again then", id="app-not-pruned"),
        pytest.param(Cluster(namespace="unlabelled"), None, "namespace app-notes is not an app's: it has no label"
                     " hosting.jarvis.io/app=notes. If nothing in it is needed, delete it by hand, then run this again",
                     id="not-an-apps-namespace"),
        pytest.param(Cluster(sources=[]), None, f"no fresh backup: app-notes/data: no ReplicationSource. {_KEEP} to remove it"
                     " without one", id="no-source"),
        pytest.param(Cluster(sources=[_source("data", **STALE)]), None, "no fresh backup: app-notes/data: last sync"
                     f" 2026-12-08T02:00:00Z is stale; latest mover no mover result yet. {_KEEP} to remove it without one", id="stale"),
        pytest.param(Cluster(record=True, pvcs=[_pvc("data", backup="paused")]), None, "no fresh backup: app-notes: a restore that began at"
                     " 2026-12-11T09:00:00Z on laptop is running, or stopped partway: if none runs, jarvis restore --namespace app-notes"
                     f" --env lab finishes it. {_KEEP} to remove it without one", id="stopped-restore"),
        pytest.param(Cluster(sources=[_source("data")]), None, f"no fresh backup: app-notes/data first sync pending. {_KEEP} to remove it without one", id="first-sync-pending"),
    ],
)  # fmt: skip
def test_remove_refuses_before_any_change(tmp_path: Path, cluster: Cluster, apps: dict | None, message: str) -> None:
    """remove changes something before refusing, --force skips more than the backup check, or a provider is judged by name prefix."""
    for force in (False, True) if apps or cluster.app or cluster.namespace == "unlabelled" else (False,):
        with pytest.raises(remove.Refused) as refused:
            _run(tmp_path, cluster, force=force, apps=apps)
        assert (str(refused.value), _changes(cluster)) == (message, [])


def test_a_second_run_finds_nothing_left(tmp_path: Path) -> None:
    """remove acts on a namespace that is already gone, or does not say that nothing is left."""
    cluster = Cluster(namespace=False, pvcs=[], sources=[], flux_system=set(), secret=False)
    assert _run(tmp_path, cluster) == ["PASS notes: nothing left to remove"]
    assert _changes(cluster) == _REMOVES[2:-1]


@pytest.mark.parametrize(
    ("cluster", "marker", "code", "out"),
    [
        pytest.param(Cluster(sources=[]), "lab", 3, f"REFUSE app remove: no fresh backup: app-notes/data: no ReplicationSource."
                     f" {_KEEP} to remove it without one\n", id="refused"),
        pytest.param(Cluster(), "lab", 0, "".join(f"{line}\n" for line in _SAID), id="removed"),
        pytest.param(Cluster(), "other", 3, "REFUSE app remove: refusing cluster whose environment marker is not ENV=lab\n",
                     id="wrong-cluster"),
        pytest.param(Cluster(pvcs=["data"]), "lab", 1, "FAIL app remove: list app-notes PVCs: invalid items\n", id="unreadable-volumes"),
    ],
)  # fmt: skip
def test_main_says_refused_and_removed_with_their_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
                                                             cluster: Cluster, marker: str, code: int, out: str) -> None:
    """remove reaches a cluster whose marker names another env, changes something without removing, or exits other than 3, 0 or 1."""
    _env(tmp_path, {})
    config = tmp_path / "kubeconfig"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("INSTANCE", str(tmp_path))
    monkeypatch.setattr(remove, "kubeconfig_for", lambda env: config)
    monkeypatch.setattr(remove, "_now", lambda: NOW)
    reply = completed([], {"data": {"jarvis_env": marker}})
    monkeypatch.setattr(remove, "kubectl", lambda args, input=None, **kw: reply if args[:3] == ["get", "configmap", "cluster-vars"] else cluster.kubectl(args))
    assert remove.main(["--env", "lab", "notes"]) == code
    assert capsys.readouterr().out == out
    assert (cluster.calls == []) == (marker != "lab")
    assert _changes(cluster) == (_REMOVES if code == 0 else [])


def test_a_name_no_app_can_have_reaches_no_cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """remove looks for, or deletes, what a name values/apps.yaml can't hold would spell."""
    monkeypatch.setattr(remove, "kubeconfig_for", lambda env: pytest.fail("read a cluster"))
    with pytest.raises(SystemExit) as exited:
        remove.main(["--env", "lab", "Notes"])
    assert (exited.value.code, capsys.readouterr().err.splitlines()[-1]) == (
        2, "jarvis app remove: error: 'Notes': An app's name is a DNS label of at most 59 characters, so app-<name> fits one.")


def _deploy_patches() -> list[dict]:
    """The patches core's app-deploy Kustomization gives a deploy/ app's own objects."""
    return next(doc for doc in yaml_docs(REPO_ROOT / "core/feature/app-hosting/app-deploy/deploy.yaml")
                if doc["kind"] == "Kustomization")["spec"]["patches"]


def _chart_patches() -> list[dict]:
    """The post-render patches of a chart app's HelmRelease, as render writes it."""
    release = next(doc for doc in _render.chart_documents("wiki", {"url": "oci://example.invalid/wiki", "version": "1.0.0"}, None)
                   if doc["kind"] == "HelmRelease")
    return [patch for renderer in release["spec"]["postRenderers"] for patch in renderer["kustomize"]["patches"]]


@pytest.mark.parametrize(("patches", "key", "value"), [
    pytest.param(_deploy_patches, "kustomize.toolkit.fluxcd.io/prune", "disabled", id="deploy"),
    pytest.param(_chart_patches, "helm.sh/resource-policy", "keep", id="chart"),
])
def test_an_apps_volumes_outlive_the_env_dropping_it(tmp_path: Path, patches, key: str, value: str) -> None:
    """Unlisting an app no longer keeps its volumes for jarvis app remove."""
    claim = {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": "data", "annotations": {"backup": "none"}}}
    other = {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": "cache"}}
    deployment = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "web"}}
    (tmp_path / "objects.yaml").write_text(yaml.safe_dump_all([claim, other, deployment]), encoding="utf-8")
    (tmp_path / "kustomization.yaml").write_text(yaml.safe_dump({"resources": ["objects.yaml"], "patches": patches()}), encoding="utf-8")
    built = {doc["metadata"]["name"]: doc["metadata"].get("annotations") for doc in yaml.safe_load_all(_kustomize_build(str(tmp_path)))}
    assert built == {"data": {"backup": "none", key: value}, "cache": {key: value}, "web": None}
