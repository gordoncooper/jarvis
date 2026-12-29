"""jarvis restore on a fake cluster with controllers: what it changes and says, and a stop at every call."""

from __future__ import annotations

import contextlib
import copy
import functools
import io
import itertools
import json
import subprocess
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess

import pytest
import yaml
from conftest import require_cli

from jarvis.backups import restore as restore_tool
from jarvis.env.runtime import kubectl_command
from support import completed, write_env_marker


def _mounting(kind: str, placement: dict, *, name: str | None = None, claim="pending", replicas=1) -> dict:
    """A Deployment, StatefulSet or CronJob whose pods mount claim, placed by placement."""
    volume = {"name": "data", "persistentVolumeClaim": {"claimName": claim}}
    template = {"template": {"spec": {**placement, "volumes": [volume]}}}
    if kind == "cronjob":
        return {"metadata": {"name": name or kind}, "spec": {"jobTemplate": {"spec": template}}}
    return {"metadata": {"name": name or kind}, "spec": {"replicas": replicas, **template}}


_START = datetime(2026, 10, 29, 6, tzinfo=UTC)
_FRESH = ("restored", "used")
_PROVISIONED = {"pv.kubernetes.io/provisioned-by": "rancher.io/local-path"}


class _Killed(BaseException):
    """The process is gone: no handler of its own can reach the cluster again."""


@functools.cache
def _stamp(seconds: int) -> str:
    return (_START + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class _Mover:
    """One VolSync mover: its pod writes claim until it has run its polls, whether or not its destination is still there."""

    destination: str
    claim: tuple[str, str]
    job: str
    as_of: str
    was: str
    left: int = 3
    killed: bool = False


class _Model:
    """kubectl on a cluster with controllers: Flux's parent and apps, Kyverno's Secrets and sources, VolSync's movers, and apps that write."""

    PLURALS = {"pods": "pod", "jobs": "job", "nodes": "node", "secrets": "secret", "replicationsources": "replicationsource"}  # noqa: RUF012

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str, str], dict] = {}
        self.managers: dict[tuple[str, str, str], str] = {}
        self.time = self.calls = self.version = 0
        self.stop: tuple[int, bool, str] | None = None
        self.stop_when: tuple[str, str, str] | None = None
        self.dead = False
        self.log: list[str] = []
        self.bad: list[str] = []
        self.data: dict[tuple[str, str], str] = {}
        self.backups: dict[tuple[str, str], str] = {}
        self.last: dict[tuple[str, str], str] = {}
        self.held: dict[str, str] = {}
        self.movers: list[_Mover] = []
        # Each claim and as-of a mover has written.
        self.written: set[tuple[str, str, str]] = set()
        self.stale: dict[tuple[str, str, str], int] = {}
        # Claims an app's pods still hold as they stop.
        self.leaving: dict[tuple[str, str], int] = {}
        self.want: set[tuple[str, str]] = set()
        self.healthy: set[tuple[str, str]] = set()
        # The as-of every wanted claim must end with, where a case names one.
        self.as_of: str | None = None
        # Apps whose pods can't be placed as they are, so their claims stay unbound until they start anew.
        self.pending: set[str] = set()
        self.git: dict[tuple[str, str, str], dict] = {}
        self.arrivals: list[Callable[[_Model], None]] = []
        self.given_up = self.recorded = self.left_writing = False
        # What a case can bend: a mover's log, movers that never end, sources that never pause, more pods and Jobs, when each
        # repository's snapshots were taken, and what a VolSync, Kyverno or Flux event between two polls does.
        self.mover_log = _RESTORED_LOG
        self.never_done = self.never_paused = False
        self.snapshots: dict[str, list[str]] = {}
        self.lagging: set[tuple[str, str]] = set()
        self.on_tick: Callable[[_Model], None] | None = None
        self.took = False
        # What happens right after a change, by how it reads; the change a run is stopped before; and the last object written.
        self.on_change: dict[str, Callable[[_Model], object]] = {}
        self.stop_before: str | None = None
        self.wrote: dict = {}
        self.changes: list[str] = []
        self.out: list[str] = []
        self.add("node", "", "node-a", metadata={"labels": {"kubernetes.io/hostname": "node-a"}})
        self.add("pv", "", "pv-old", spec=_volume([("kubernetes.io/hostname", "In", ["node-gone"])]))
        self.add("configmap", "flux-system", "cluster-vars", data={"jarvis_env": "env-00"})
        self.add("cronjob", "platform-backups", "restic-check", spec={"suspend": False, "jobTemplate": {"spec": {"template": {"spec": {
            "containers": [{"name": "restic", "image": "restic", "volumeMounts": []}], "volumes": []}}}}})
        self.add("kustomization", "flux-system", "platform", spec={}, status={"inventory": {"entries": [{"id": "core_core_apps_Deployment"}]}})

    # What a case is made of.

    def add(self, kind: str, namespace: str, name: str, *, metadata: dict | None = None, **body: object) -> dict:
        self.version += 1
        meta = {"name": name, "uid": f"uid-{self.version}", "creationTimestamp": _stamp(self.time), "resourceVersion": str(self.version),
                **({"namespace": namespace} if namespace else {}), **(metadata or {})}  # fmt: skip
        if namespace and kind == "pvc" and ("namespace", "", namespace) not in self.objects:
            self.add("namespace", "", namespace)
        self.objects[kind, namespace, name] = obj = {"metadata": meta, **body}
        return obj

    def claim(self, name: str, data: str = "live", *, namespace: str = "demo", flux: str | None = "kustomization", want: bool = True,
              backup: str | None = None) -> None:
        """A claim, backed up unless backup says none: live data on a node still there, lost on one that is gone, or none while unbound."""
        volume = {"live": f"pv-{name}", "lost": "pv-old", "none": ""}[data]
        labels = _owned(flux, namespace)
        self.add("pvc", namespace, name, spec={"volumeName": volume}, metadata={
            "creationTimestamp": "2026-10-29T00:00:10Z", "labels": labels, **({"annotations": {"backup": backup}} if backup else {})})  # fmt: skip
        self.data[namespace, name] = data
        if want and not backup:
            self.want.add((namespace, name))
        elif data == "live":
            self.healthy.add((namespace, name))
        if flux:
            self.owner(flux, namespace)["claims"].append(name)
            self.list_in(flux, namespace, f"{namespace}_{name}__PersistentVolumeClaim")
        self.kyverno(namespace, name)

    def app(self, kind: str, name: str, *claims: str, namespace: str = "demo", replicas: int = 2, flux: str | None = "kustomization",
            forged: bool = False) -> None:
        obj = _mounting(kind, {}, name=name, claim=claims[0], replicas=replicas)
        template = _pod_spec(kind, obj)
        template["volumes"] = [{"name": claim, "persistentVolumeClaim": {"claimName": claim}} for claim in claims]
        labels = _owned(flux, namespace) | (_owned("kustomization", "platform") if forged else {})
        self.add(kind, namespace, name, metadata={"labels": labels}, spec=obj["spec"])
        if flux:
            self.owner(flux, namespace)["apps"][kind, name] = replicas
            self.list_in(flux, namespace, f"{namespace}_{name}_{'batch' if kind == 'cronjob' else 'apps'}_{_KINDS[kind]}")

    def noted(self) -> bool:
        """Whether every lost claim is in a record, with the --node it was given: a restore stopped before that has changed nothing."""
        return all(_record(self, namespace) for (namespace, _), data in self.data.items() if data == "lost")

    def node_returns(self) -> None:
        """The lost node comes back, and every volume still claimed on it with its data."""
        self.add("node", "", "node-gone", metadata={"labels": {"kubernetes.io/hostname": "node-gone"}})
        for claim in [claim for claim, data in self.data.items() if data == "lost"]:
            self.data[claim] = "live"
            self.want.discard(claim)
            self.healthy.add(claim)

    def owner(self, kind: str, namespace: str) -> dict:
        """What Git holds for an app's Kustomization or HelmRelease, which its own parent Kustomization applies."""
        if (kind, "flux-system", namespace) not in self.objects:
            self.add(kind, "flux-system", namespace, spec={}, status={"inventory": {"entries": []}})
        return self.git.setdefault((kind, "flux-system", namespace), {"claims": [], "apps": {}})

    def list_in(self, kind: str, namespace: str, entry: str) -> None:
        self.objects[kind, "flux-system", namespace]["status"]["inventory"]["entries"].append({"id": entry})

    def hold(self, *repositories: str) -> None:
        self.add("configmap", "kube-system", restore_tool.HOLD_NAME, data={"repos": "\n".join(repositories) + "\n"})
        for kind, namespace, name in list(self.objects):
            if kind == "pvc":
                self.kyverno(namespace, name)

    # The controllers.

    def held_back(self) -> bool:
        return ("configmap", "kube-system", restore_tool.HOLD_NAME) in self.objects

    def kyverno(self, namespace: str, name: str, *, as_was: bool = False) -> None:
        """What Kyverno makes for a claim it saw written, once nothing it made from an older one has the name; or a source it brings back, paused as it was."""
        claim = self.objects.get(("pvc", namespace, name))
        if claim is None or claim["metadata"].get("annotations", {}).get("backup") == "none":
            return
        made = {"labels": {"generate.kyverno.io/trigger-uid": claim["metadata"]["uid"]}}
        if ("secret", namespace, f"restic-{name}") not in self.objects:
            self.add("secret", namespace, f"restic-{name}", metadata=made)
        if not claim["spec"].get("volumeName"):
            return
        paused = as_was or not self.never_paused and (self.held_back() or claim["metadata"].get("annotations", {}).get("backup") == "paused")
        source = self.objects.get(("replicationsource", namespace, name))
        if source is None:
            source = self.add("replicationsource", namespace, name, metadata=made, spec={"paused": True})
            # VolSync takes a snapshot at once, paused or not, and uploads it once it isn't.
            self.held[source["metadata"]["uid"]] = self.data[namespace, name]
        elif paused and not source["spec"]["paused"]:
            # Its schedule comes due while it is paused.
            self.held[source["metadata"]["uid"]] = self.data[namespace, name]
        if source["spec"]["paused"] and not paused:
            if self.data[namespace, name] not in _FRESH and (namespace, name) in self.want and not self.given_up and self.log:
                self.bad.append(f"backups of {name} resumed over data not back")
            self.backups[namespace, name] = self.held.pop(source["metadata"]["uid"])
        source["spec"]["paused"] = paused

    def volsync(self, namespace: str, name: str) -> None:
        """A destination applied: a mover for a new one or another as-of, the same mover for a new id."""
        destination = self.objects["replicationdestination", namespace, name]
        spec, status = destination["spec"], destination["status"]
        uid, claim = destination["metadata"]["uid"], (namespace, spec["restic"]["destinationPVC"])
        running = [mover for mover in self.movers if mover.destination == uid and not mover.killed]
        if running and status.get("as_of") == spec["restic"]["restoreAsOf"]:
            return
        if not running and status.get("lastManualSync") == spec["trigger"]["manual"]:
            return
        for mover in running:
            mover.killed, mover.left = True, 2
        status["as_of"] = spec["restic"]["restoreAsOf"]
        body = self.objects["pvc", *claim]
        if any(mover.claim == claim and mover.destination != uid for mover in self.movers):
            self.bad.append(f"a mover wrote {claim[1]} beside a killed one")
        if claim in self.leaving:
            self.bad.append(f"a mover wrote {claim[1]} beside the app's last pod")
        if (*claim, spec["restic"]["restoreAsOf"]) in self.written:
            self.bad.append(f"restored {claim[1]} twice")
        self.written.add((*claim, spec["restic"]["restoreAsOf"]))
        if self.data[claim] == "used":
            self.bad.append(f"rolled back {claim[1]}, which its app had written to")
        if ("secret", namespace, spec["restic"]["repository"]) not in self.objects:
            self.bad.append(f"a mover started before {claim[1]} had its Secret")
        was, self.data[claim] = self.data[claim], "half"
        self.movers.append(_Mover(uid, claim, f"volsync-dst-{name}", spec["restic"]["restoreAsOf"], was))
        if not body["spec"].get("volumeName"):
            body["spec"]["volumeName"] = f"pv-{claim[1]}"
            self.kyverno(*claim)

    def reconcile(self, key: tuple[str, str, str]) -> None:
        """An app's Kustomization, or its HelmRelease as an upgrade lands, applies what Git holds, unless it is suspended."""
        if self.objects[key]["spec"].get("suspend"):
            return
        namespace = key[2]
        for (kind, name), replicas in self.git[key]["apps"].items():
            app = self.objects[kind, namespace, name]
            if kind != "cronjob":
                app["spec"]["replicas"] = replicas
            elif self.managers.get((kind, namespace, name), "").startswith("kubectl"):
                app["spec"]["suspend"] = False
        for name in self.git[key]["claims"]:
            claim = self.objects.get(("pvc", namespace, name))
            if claim is None:
                self.add("pvc", namespace, name, metadata={"labels": _owned(key[0], namespace)}, spec={"volumeName": ""})
                self.data[namespace, name] = "none"
                self.kyverno(namespace, name)
            elif self.managers.get(("pvc", namespace, name), "").startswith("kubectl") and claim["metadata"].get("annotations", {}).pop("backup", None):
                self.kyverno(namespace, name)

    def flux(self) -> None:
        """The parents' interval: each drops what a manager named kubectl… set on its child, which then reconciles."""
        for key in self.git:
            if self.managers.get(key, "").startswith("kubectl"):
                self.objects[key]["spec"].pop("suspend", None)
            self.reconcile(key)

    def tick(self) -> None:
        """One poll's worth of time."""
        if self.on_tick:
            self.on_tick(self)
        for claim in sorted(self.lagging):
            self.kyverno(*claim)
        self.lagging.clear()
        self.leaving = {claim: left - 1 for claim, left in self.leaving.items() if left > 1}
        self.flux()
        for key in [key for key, left in self.stale.items() if left <= 0]:
            # Kyverno makes nothing for a claim written while these were there, until the claim is written again.
            del self.stale[key], self.objects[key]
        self.stale = {key: left - 1 for key, left in self.stale.items()}
        for mover in list(self.movers):
            mover.left -= 0 if self.never_done and not mover.killed else 1
            if mover.left > 0:
                continue
            self.movers.remove(mover)
            if mover.killed:
                continue
            self.data[mover.claim] = "restored" if "Restic completed" in self.mover_log and "No eligible" not in self.mover_log else mover.was
            self.last[mover.claim] = mover.as_of
            destination = next(obj for (kind, *_), obj in self.objects.items()
                               if kind == "replicationdestination" and obj["metadata"]["uid"] == mover.destination)  # fmt: skip
            destination["status"] |= {"lastManualSync": destination["spec"]["trigger"]["manual"],
                                      "latestMoverStatus": {"result": "Successful", "logs": self.mover_log}}  # fmt: skip
        self.live()

    def live(self) -> None:
        """Every app that can run does: it binds its claims, and writes."""
        for (kind, namespace, name), app in list(self.objects.items()):
            if kind not in _KINDS or namespace == "platform-backups":
                continue
            spec = app["spec"]
            if name in self.pending or (spec.get("suspend") if kind == "cronjob" else not spec["replicas"]):
                continue
            claims = [(namespace, volume["persistentVolumeClaim"]["claimName"]) for volume in _pod_spec(kind, app)["volumes"]]
            bodies = [body for claim in claims if (body := self.objects.get(("pvc", *claim)))]
            if len(bodies) < len(claims) or any(self.data[claim] == "lost" for claim in claims):
                continue
            if any(mover.claim in claims for mover in self.movers):
                self.bad.append(f"{name} ran beside a mover")
            back = {self.data[claim] in _FRESH for claim in claims if claim in self.want}
            if len(back) > 1 and not self.given_up:
                self.bad.append(f"{name} ran on some claims restored and some not")
            for claim, body in zip(claims, bodies, strict=True):
                if not body["spec"].get("volumeName"):
                    body["spec"]["volumeName"] = f"pv-{claim[1]}"
                    self.data[claim] = "empty"
                    self.kyverno(*claim)
                if self.data[claim] == "restored":
                    self.data[claim] = "used"

    def pods(self, namespace: str) -> list[dict]:
        found = [obj for (kind, where, _), obj in self.objects.items() if kind == "pod" and where == namespace]
        for (kind, where, name), app in self.objects.items():
            if kind in ("deployment", "statefulset") and where == namespace and app["spec"]["replicas"]:
                found.append({"metadata": {"name": f"{name}-0"}, "spec": _pod_spec(kind, app), "status": {"phase": "Running"}})
        for (where, name), _ in self.leaving.items():
            if where == namespace:
                found.append({"metadata": {"name": "stopping", "deletionTimestamp": "now"}, "status": {"phase": "Running"},
                              "spec": {"volumes": [{"persistentVolumeClaim": {"claimName": name}}]}})  # fmt: skip
        for mover in self.movers:
            if mover.claim[0] == namespace:
                volumes = [{"persistentVolumeClaim": {"claimName": mover.claim[1]}}]
                found.append({"metadata": {"name": f"{mover.job}-x", "ownerReferences": [{"kind": "Job", "name": mover.job, "controller": True}],
                                           **({"deletionTimestamp": "now"} if mover.killed else {})},
                              "spec": {"volumes": volumes}, "status": {"phase": "Running"}})  # fmt: skip
        return found

    def jobs(self, namespace: str) -> list[dict]:
        found = [obj for (kind, where, _), obj in self.objects.items() if kind == "job" and where == namespace]
        return found + [{"metadata": {"name": mover.job, "ownerReferences": [
                            {"kind": "ReplicationDestination", "name": f"restore-{mover.claim[1]}", "controller": True}]},
                         "spec": {"parallelism": 1, "template": {"spec": {"volumes": [{"persistentVolumeClaim": {"claimName": mover.claim[1]}}]}}}}
                        # Kubernetes collects a killed mover's Job a moment after its destination, and its pod later.
                        for mover in self.movers if mover.claim[0] == namespace and (not mover.killed or mover.left > 1)]  # fmt: skip

    # The API server.

    def kubectl(self, args: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        argv = list(args)
        if self.dead:
            raise _Killed
        self.calls += 1
        self.log.append(argv[0])
        if self.stop_before and argv[0] not in ("get", "logs") and _said(argv, input) == self.stop_before:
            raise KeyboardInterrupt
        if self.stop is None or self.stop[0] != self.calls:
            out = self.answer(argv, input)
            if self.stop_when not in self.objects:
                return out
            self.dead = True
            raise _Killed
        _, after, how = self.stop
        if after:
            self.answer(argv, input)
        if how == "error":
            return completed(argv, returncode=1, stderr="Unable to connect to the server: lost")
        self.dead = how == "kill"
        raise _Killed if self.dead else KeyboardInterrupt

    def answer(self, argv: list[str], input: str | None) -> CompletedProcess[str]:
        if argv[0] == "get":
            return self.get(argv)
        if argv[0] == "logs":
            return completed(argv, self.objects["pod", argv[3], argv[1]]["log"])
        self.time += 1
        self.changes.append(_said(argv, input))
        out = self.change(argv, input)
        self.live()
        if after := self.on_change.pop(self.changes[-1], None):
            after(self)
        return out

    def get(self, argv: list[str]) -> CompletedProcess[str]:
        namespace = "" if "-n" not in argv else argv[argv.index("-n") + 1]
        kinds = [self.PLURALS.get(kind, kind) for kind in argv[1].split(",")]
        if not argv[2].startswith("-"):
            obj = self.objects.get((kinds[0], namespace, argv[2]))
            return _missing(argv) if obj is None else completed(argv, f"{kinds[0]}/{argv[2]}\n" if "name" in argv else obj)
        if kinds == ["pod"]:
            found = self.pods(namespace)
        elif kinds == ["job"]:
            found = self.jobs(namespace)
        else:
            found = [obj for (kind, where, _), obj in self.objects.items() if kind in kinds and ("-A" in argv or where == namespace)]
        if "-l" in argv:
            label, _, value = argv[argv.index("-l") + 1].partition("=")
            found = [obj for obj in found if label in obj["metadata"].get("labels", {}) and value in ("", obj["metadata"]["labels"][label])]
        return completed(argv, "".join(f"{obj['metadata']['name']}\n" for obj in found) if "name" in argv else {"items": found})

    def change(self, argv: list[str], input: str | None) -> CompletedProcess[str]:
        manager = next((arg.partition("=")[2] for arg in argv if arg.startswith("--field-manager=")), f"kubectl-{argv[0]}")
        if argv[0] in ("create", "replace", "apply"):
            return self.write(argv, manager, yaml.safe_load(input or "") if argv[0] == "apply" else json.loads(input or ""))
        if "--raw" in argv:
            namespace, _, name = argv[2].split("/")[4:]
            claim, uid = self.objects.get(("pvc", namespace, name)), json.loads(input or "").get("preconditions", {}).get("uid")
            if claim is None or uid and claim["metadata"]["uid"] != uid:
                return _missing(argv) if claim is None else completed(argv, returncode=1, stderr="Error from server (Conflict): Precondition failed: UID")
            self.delete(("pvc", namespace, name))
            return completed(argv, "{}")
        kind, name, namespace = argv[1], argv[2], argv[argv.index("-n") + 1]
        key = (kind, namespace, name)
        obj = self.objects.get(key)
        if obj is None:
            return completed(argv) if "--ignore-not-found=true" in argv else _missing(argv)
        if argv[0] == "scale":
            if obj["spec"]["replicas"] and argv[-1] == "--replicas=0":
                self.leaving |= {(namespace, volume["persistentVolumeClaim"]["claimName"]): 2 for volume in _pod_spec(kind, obj)["volumes"]}
            obj["spec"]["replicas"] = int(argv[-1].partition("=")[2])
            self.pending.discard(name)
        elif argv[0] == "patch":
            obj["spec"] |= json.loads(argv[argv.index("-p") + 1])["spec"]
            self.managers[key] = manager
            if key == ("kustomization", "flux-system", "platform"):
                self.bad.append("suspended a Kustomization that doesn't apply the app")
            if key in self.git:
                self.reconcile(key)
            if kind == "replicationdestination":
                self.volsync(namespace, name)
        elif argv[0] == "annotate":
            annotations = obj["metadata"].setdefault("annotations", {})
            before = dict(annotations)
            for arg in argv[5:]:
                if arg.endswith("-"):
                    annotations.pop(arg[:-1], None)
                elif not arg.startswith("--"):
                    annotations.update([arg.split("=", 1)])
                    self.managers[key] = manager
            if annotations != before:
                self.kyverno(namespace, name)
        elif argv[0] == "delete":
            self.delete(key)
        else:
            raise AssertionError(argv)
        return completed(argv, "done\n")

    def delete(self, key: tuple[str, str, str]) -> None:
        kind, namespace, name = key
        obj = self.objects.pop(key)
        if kind == "replicationdestination":
            for mover in self.movers:
                if mover.destination == obj["metadata"]["uid"]:
                    mover.killed, mover.left = True, 2
                    if not self.given_up and self.as_of in (None, obj["spec"]["restic"]["restoreAsOf"]):
                        self.bad.append(f"killed {name}'s mover, which it could have gone on with")
        elif kind == "replicationsource":
            self.held.pop(obj["metadata"]["uid"], None)
            self.kyverno(namespace, name, as_was=obj["spec"]["paused"])
        elif kind == "pvc":
            if self.data[namespace, name] != "lost":
                self.bad.append(f"deleted {name} with its data ({self.data[namespace, name]})")
            self.data[namespace, name] = "none"
            self.stale |= dict.fromkeys(((made, namespace, f"{prefix}{name}") for made, prefix in (("secret", "restic-"), ("replicationsource", ""))
                                         if (made, namespace, f"{prefix}{name}") in self.objects), 1)  # fmt: skip

    def write(self, argv: list[str], manager: str, doc: dict) -> CompletedProcess[str]:
        kind = "pvc" if doc["kind"] == "PersistentVolumeClaim" else str(doc["kind"]).lower()
        meta = doc["metadata"]
        key = (kind, meta["namespace"], meta["name"])
        if self.on_change:
            self.wrote = copy.deepcopy(doc)
        body = {field: value for field, value in doc.items() if field not in ("kind", "apiVersion", "metadata")}
        old = self.objects.get(key)
        if argv[0] == "create" and old is not None:
            return completed(argv, returncode=1, stderr=f'Error from server (AlreadyExists): {kind} "{meta["name"]}" already exists')
        if argv[0] == "replace" and (old is None or old["metadata"]["resourceVersion"] != meta["resourceVersion"]):
            return _missing(argv) if old is None else completed(argv, returncode=1, stderr="Error from server (Conflict): the object has been modified")
        if old is None:
            obj = self.add(kind, meta["namespace"], meta["name"], metadata={field: meta[field] for field in ("labels", "annotations", "ownerReferences") if field in meta}, **body)
        else:
            self.version += 1
            old.update(body)
            old["metadata"]["resourceVersion"] = str(self.version)
            obj = old
        if kind == "replicationdestination":
            obj.setdefault("status", {})
            self.volsync(*key[1:])
        elif kind == "pvc":
            obj["spec"].setdefault("volumeName", "")
            self.data[key[1:]] = "none"
            self.managers[key] = manager
            self.lagging.add(key[1:])
        elif kind == "configmap" and argv[0] != "apply":
            self.recorded = self.took = True
        elif kind == "pod":
            repositories = obj["spec"]["containers"][0]["command"][4:]
            taken = {name: [{"time": stamp, "paths": ["/data"]} for stamp in self.snapshots.get(name, ["2026-10-28T01:00:00.5Z"])] for name in repositories}
            obj["log"] = "".join(f"{name} {json.dumps(found)}\n" for name, found in taken.items())
            obj["status"] = {"phase": "Succeeded"}
        return completed(argv, obj)

    # A run, and what a stop leaves.

    def sleep(self, seconds: float) -> None:
        self.time += int(seconds) or 1
        self.tick()

    def run(self, **flags: object) -> int | str:
        self.dead, out = False, io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                return restore_tool.run(self.kubectl, **{  # type: ignore[arg-type]
                    "env": "env-00", "in_namespace": "demo", "all_pvcs": False, "kubeconfig": _KUBECONFIG, "monotonic": lambda: self.time,
                    "sleep": self.sleep, "now": lambda: _START.timestamp() + self.time, "pause_budget_s": 60, "restore_budget_s": 60, **flags})  # fmt: skip
            except (KeyboardInterrupt, _Killed):
                return "stopped"
            finally:
                self.out = out.getvalue().splitlines()

    def between(self, polls: int) -> None:
        """The time from one command to the next, with every parent's interval in it."""
        if self.arrivals:
            self.arrivals.pop(0)(self)
        for _ in range(polls):
            self.tick()

    def left(self) -> list[str]:
        """What the last command left wrong."""
        bad = list(self.bad)
        for namespace, name in sorted(self.want):
            if not self.given_up and self.data[namespace, name] not in _FRESH:
                bad.append(f"{name} is {self.data[namespace, name]}")
            elif self.as_of and self.last[namespace, name] != self.as_of:
                bad.append(f"{name} is back as of {self.last[namespace, name]}")
            elif not self.given_up and self.backups.get((namespace, name)) not in _FRESH:
                bad.append(f"the newest backup of {name} holds {self.backups.get((namespace, name))} data")
        for (kind, namespace, name), obj in self.objects.items():
            meta, spec = obj["metadata"], obj.get("spec", {})
            if kind == "pvc" and (namespace, name) in self.healthy and (namespace, name) in self.last:
                bad.append(f"restored {name}, which needed nothing")
            if spec.get("suspend") or kind in _FLUX_KINDS and "suspend" in spec:
                bad.append(f"{kind} {name} left suspended, or its suspend where Flux won't clear it")
            if kind in ("deployment", "statefulset") and spec["replicas"] != 2:
                bad.append(f"{name} left at {spec['replicas']}")
            if meta.get("annotations", {}).get("backup") == "paused" or kind == "replicationsource" and (
                    spec["paused"] or meta["labels"]["generate.kyverno.io/trigger-uid"] != self.objects["pvc", namespace, name]["metadata"]["uid"]):
                bad.append(f"backups of {name} left paused")
            if kind == "replicationdestination" or kind == "configmap" and namespace == "kube-system":
                bad.append(f"{kind} {name} left")
        return sorted({*bad, *(f"a mover still writes {mover.claim[1]}" for mover in self.movers)})


_FLUX_KINDS = ("kustomization", "helmrelease")
_KINDS = {"deployment": "Deployment", "statefulset": "StatefulSet", "cronjob": "CronJob"}
_RESTORED_LOG = "restoring snapshot 3727b648 of [/data] at 2026-10-28 01:00:00 by root@volsync to .\nRestic completed in 2s"


def _owned(flux: str | None, name: str) -> dict:
    prefix = {"kustomization": "kustomize", "helmrelease": "helm"}.get(flux or "")
    return {f"{prefix}.toolkit.fluxcd.io/name": name, f"{prefix}.toolkit.fluxcd.io/namespace": "flux-system"} if prefix else {}


def _pod_spec(kind: str, obj: dict) -> dict:
    spec = obj["spec"]["jobTemplate"]["spec"] if kind == "cronjob" else obj["spec"]
    return spec["template"]["spec"]


def _said(argv: list[str], input: str | None) -> str:
    """A change as a test reads it: its words, or the object it wrote."""
    if "--raw" in argv:
        return f"delete {argv[2]}"
    if argv[-1] != "-":
        return " ".join(argv)
    doc = json.loads(input or "") if argv[0] != "apply" else yaml.safe_load(input or "")
    return f"{argv[0]} {doc['kind']} {doc['metadata']['namespace']}/{doc['metadata']['name']}"


def _missing(argv: list[str]) -> CompletedProcess[str]:
    return completed(argv, returncode=1, stderr=f'Error from server (NotFound): {argv[1]} "{argv[2]}" not found')


_KUBECONFIG = Path("/home/op/.kube/jarvis-env-00.yaml")
_KUBECTL = kubectl_command(_KUBECONFIG)
_ALL = {"in_namespace": None, "all_pvcs": True}
_NODE = {"node": "node-a"}
_AS_OF = "2026-10-29T00:00:09Z"  # a second before the claims were made
_MOVER_LINE = "restoring snapshot 3727b648 of [/data] at 2026-10-28 01:00:00 by root@volsync to ."
_NO_SNAPSHOT_LOG = "No eligible snapshots found\n=== No data will be restored ===\nRestic completed in 1s"
_NONE_RESTORED = "SUMMARY restored=0 accepted=0 retired=0"
_ONE_RESTORED = "SUMMARY restored=1 accepted=0 retired=0"
_STOPPED = "demo: this restore stopped partway; run it again to finish, and it starts the app last."
_NOTHING_WRITTEN = (f"demo/drill has no snapshot as of {_AS_OF}, so nothing was written to it: run it again with --namespace demo"
                    " --as-of <time>, or with --accept-empty demo/drill to go on with it as it is.")


def _suspend(state: bool, kind: str = "kustomization", name: str = "demo", namespace: str = "flux-system") -> str:
    """The patch that suspends an object, under a name Flux leaves alone, or resumes it under one Flux clears."""
    patch = f"patch {kind} {name} -n {namespace} --type merge -p {json.dumps({'spec': {'suspend': state}})}"
    return patch + (" --field-manager=jarvis-restore" if state else "")


def _scale(replicas: int, workload: str = "deployment writer") -> str:
    return f"scale {workload} -n demo --replicas={replicas}"


def _pause(claim: str = "drill") -> str:
    return f"annotate pvc {claim} -n demo backup=paused --overwrite --field-manager=jarvis-restore"


def _write(claim: str = "drill") -> str:
    return f"create ReplicationDestination demo/restore-{claim}"


def _delete_claim(claim: str = "drill") -> str:
    return f"delete /api/v1/namespaces/demo/persistentvolumeclaims/{claim}"


def _delete(kind: str, name: str, namespace: str = "demo") -> str:
    return f"delete {kind} {name} -n {namespace} --wait=true --ignore-not-found=true"


def _resume(claim: str = "drill") -> list[str]:
    """A claim's backups resumed: its paused source goes first."""
    return [_delete("replicationsource", claim), f"annotate pvc {claim} -n demo backup-"]


_LIFT = _delete("configmap", restore_tool.HOLD_NAME, "kube-system")


def _changes(cluster: _Model) -> list[str]:
    """What restore changed, but for its records and its snapshots pod."""
    return [change for change in cluster.changes if "jarvis-restore-" not in change]


def _drill(data: str = "live", *, app: bool = True, flux: str | None = None, **claim: object) -> _Model:
    """Claim demo/drill, and Deployment writer on it."""
    cluster = _Model()
    cluster.claim("drill", data, flux=flux, **claim)  # type: ignore[arg-type]
    if app:
        cluster.app("deployment", "writer", "drill", flux=flux)
    return cluster


def _lines(*claims: str, as_of: str = _AS_OF) -> list[str]:
    """What restore prints for each claim it restores."""
    return [line for claim in claims for line in (f"pause {claim}", f"restore {claim} as-of {as_of}", f"PASS restore {claim}: {_MOVER_LINE}")]


def _record(cluster: _Model, namespace: str = "demo") -> dict | None:
    return cluster.objects.get(("configmap", "kube-system", f"jarvis-restore-{namespace}"))


@pytest.fixture(autouse=True)
def _instance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """restore checks env-00's repository marker in the instance before it reads the cluster."""
    write_env_marker(tmp_path, "env-00", core_git_ref="refs/tags/v0.2.0")
    monkeypatch.setenv("INSTANCE", str(tmp_path))
    monkeypatch.setattr(restore_tool.socket, "gethostname", lambda: "laptop")


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        pytest.param([], "one of the arguments --namespace --all is required", id="neither"),
        pytest.param(["--namespace", "demo", "--all"], "argument --all: not allowed with argument --namespace",
                     id="both"),
    ],
)
def test_cli_takes_one_namespace_or_all(argv: list[str], error: str, capsys) -> None:
    """jarvis restore restores one namespace or every PVC, so it refuses neither flag and both."""
    with pytest.raises(SystemExit) as refused:
        restore_tool.main(["--env", "env-00", *argv])
    out, err = capsys.readouterr()
    assert (refused.value.code, out, err.splitlines()[-1]) == (2, "", f"jarvis restore: error: {error}")


def test_kubectl_is_bound_to_the_environment_file(tmp_path: Path, monkeypatch, capsys) -> None:
    """restore runs kubectl on the default kubeconfig instead of the env's own (the marker read first names another env, so that is its only call)."""
    kubeconfig = tmp_path / ".kube" / "jarvis-env-00.yaml"
    kubeconfig.parent.mkdir()
    kubeconfig.touch()
    monkeypatch.setenv("HOME", str(tmp_path))
    seen: list[list[str]] = []

    def record(argv: list[str], **_kwargs: object) -> CompletedProcess[str]:
        seen.append(argv)
        return completed(argv, {"data": {"jarvis_env": "env-other"}})

    monkeypatch.setattr(subprocess, "run", record)
    assert restore_tool.main(["--env", "env-00", "--namespace", "demo"]) == 3
    assert seen == [["kubectl", "--kubeconfig", str(kubeconfig), "get", "configmap", "cluster-vars",
                     "-n", "flux-system", "-o", "json"]]  # fmt: skip
    assert capsys.readouterr().out == (
        "SUMMARY restored=0 accepted=0 retired=0\nREFUSE refusing cluster whose environment marker is not ENV=env-00\n"
    )


def test_repository_environment_marker_must_match(tmp_path: Path) -> None:
    """An instance whose env-00 marker names another env refuses before any kubectl call."""
    write_env_marker(tmp_path, "env-00", "wrong-env")
    cluster = _drill()
    assert cluster.run() == 4
    assert cluster.out == [_NONE_RESTORED, "FAIL ENV=env-00 does not match its repository marker"]
    assert cluster.calls == 0


def _other_marker(cluster: _Model) -> None:
    cluster.objects["configmap", "flux-system", "cluster-vars"]["data"]["jarvis_env"] = "wrong-env"


def _unbound(*workloads: tuple[str, dict]) -> Callable[[_Model], None]:
    """Claim demo/pending, unbound, with workloads that mount it, each placed by its pod spec."""
    def change(cluster: _Model) -> None:
        cluster.claim("pending", "none", flux=None)
        for kind, placement in workloads:
            cluster.add(kind, "demo", kind, spec=_mounting(kind, placement)["spec"])

    return change


def _job(cluster: _Model) -> None:
    volume = {"persistentVolumeClaim": {"claimName": "drill"}}
    for name, status in (("finished", {"conditions": [{"type": "Complete", "status": "True"}]}), ("migrate", {})):
        cluster.add("job", "demo", name, spec={"template": {"spec": {"volumes": [volume]}}}, status=status)


def _set_that_deletes(cluster: _Model) -> None:
    """StatefulSet db, which deletes claim data-db-0 once it is scaled down."""
    cluster.claim("data-db-0", flux=None)
    cluster.add("statefulset", "demo", "db", spec={"replicas": 1, "template": {"spec": {"volumes": []}}, "volumeClaimTemplates": [{"metadata": {"name": "data"}}],
                                                   "persistentVolumeClaimRetentionPolicy": {"whenScaled": "Delete"}})  # fmt: skip


def _without(*key: str) -> Callable[[_Model], None]:
    return lambda cluster: cluster.objects.pop(key)  # type: ignore[arg-type,return-value]


def _later_snapshots(cluster: _Model) -> None:
    """Two claims backed up only since they were made, as a live app's are, beside one with an older snapshot."""
    cluster.claim("other", flux=None)
    cluster.claim("older", flux=None)
    cluster.snapshots = {"ns-demo/pvc-drill": ["2026-10-29T01:00:00Z", "2026-10-29T03:00:00.25+01:00"], "ns-demo/pvc-other": []}


def _old_sources(*names: str) -> Callable[[_Model], None]:
    """Claims made again, whose sources Kyverno made for the ones before them."""
    def change(cluster: _Model) -> None:
        for name in names:
            if name != "drill":
                cluster.claim(name, flux=None)
            cluster.objects["replicationsource", "demo", name]["metadata"]["labels"]["generate.kyverno.io/trigger-uid"] = "old"
    return change


def _made_again(cluster: _Model) -> None:
    """A live claim with a backup from before it was made and two since, as a rebuild, --node or a move leaves one."""
    cluster.snapshots["ns-demo/pvc-drill"] = ["2026-10-28T01:00:00.5Z", "2026-10-29T01:00:00Z", "2026-10-29T03:00:00.25+01:00"]


def _made_again_beside_a_new_one(cluster: _Model) -> None:
    """The same, beside a claim backed up only since it was made."""
    _made_again(cluster)
    cluster.claim("other", flux=None)
    cluster.snapshots["ns-demo/pvc-other"] = ["2026-10-29T01:00:00Z"]


def _of_another_core(cluster: _Model) -> None:
    cluster.add("configmap", "kube-system", "jarvis-restore-demo", metadata={"labels": {"restore.jarvis.io/namespace": "demo"}},
                data={"format": "2", "core": "refs/tags/v9.0.0", "run": "theirs"})  # fmt: skip


def _hold_drill(cluster: _Model) -> None:
    cluster.hold("ns-demo/pvc-drill")


_ENROLL = (f": Kyverno makes it once the claim changes: run {_KUBECTL} annotate pvc drill -n demo touched=$(date +%s) --overwrite, then this again;"
           " or set backup=none on a claim core doesn't back up")
_NEWEST = " (its newest is of 2026-10-29T02:00:00Z)"
_ROLLS_BACK = ("demo/drill has a backup of 2026-10-28T01:00:00Z from before the claim was made and one of 2026-10-29T02:00:00Z since: the older"
               " would go over newer data, so nothing was changed: run it again with --as-of <time>")


def _renew(*names: str) -> str:
    """The steps that give claims their own source and Secret, as restore prints them."""
    return (f"Run {_KUBECTL} delete pod -n kyverno -l app.kubernetes.io/component=background-controller;"
            f" {_KUBECTL} delete {' '.join(f'replicationsource/{name} secret/restic-{name}' for name in names)} -n demo;"
            f" {_KUBECTL} annotate pvc {' '.join(names)} -n demo touched=$(date +%s) --overwrite; then this restore again")


def _stopped_before_any_change(change: Callable[[_Model], object] | None, flags: dict) -> tuple[int | str, list[str]]:
    """A run's exit code and last line, once it has changed nothing and left no snapshots pod behind."""
    cluster = _drill()
    if change:
        change(cluster)
    before = _record(cluster)
    code = cluster.run(**flags)
    assert (_changes(cluster), _record(cluster), ("pod", "platform-backups", "jarvis-restore-snapshots") in cluster.objects) == ([], before, False)
    return code, cluster.out


@pytest.mark.parametrize(
    ("change", "flags", "message"),
    [
        pytest.param(_hold_drill, {"in_namespace": "typo"}, "no PVC to restore", id="no-pvc-in-namespace"),
        # --namespace "", say from a variable that isn't set.
        pytest.param(None, {"in_namespace": None}, "pass --namespace <namespace> or --all", id="an-empty-namespace"),
        pytest.param(None, {"as_of": "yesterday"}, "--as-of must be RFC3339: yesterday", id="as-of-not-a-time"),
        pytest.param(None, {"as_of": "2026-10-28T12:00:00"}, "--as-of must include a timezone: 2026-10-28T12:00:00", id="as-of-without-a-timezone"),
        pytest.param(None, {"retire": ["ns-other/pvc-gone"]}, "--retire is only valid with --all", id="retire-without-all"),
        pytest.param(None, {"accept_empty": ["other/missing"]}, "accepted PVC is not selected: other/missing", id="accept-empty-unselected"),
        pytest.param(_hold_drill, {**_ALL, "retire": ["ns-other/pvc-gone"]},
                     "retired repository is not missing from the hold: ns-other/pvc-gone", id="retire-not-in-hold"),
        pytest.param(_hold_drill, {**_ALL, "retire": ["ns-demo/pvc-drill"]},
                     "retired repository is not missing from the hold: ns-demo/pvc-drill", id="retire-with-a-pvc"),
        pytest.param(_unbound(), {"node": "node-z"}, 'node node-z: Error from server (NotFound): node "node-z" not found', id="unknown-node"),
        pytest.param(_unbound(), {"node": "Node_A"}, "invalid node name: Node_A", id="invalid-node-name"),
        pytest.param(None, {"give_up": True}, "demo: no stopped restore to give up", id="nothing-to-give-up"),
        pytest.param(None, {**_ALL, "give_up": True}, "--give-up takes --namespace and nothing else", id="give-up-all"),
    ],
)  # fmt: skip
def test_an_option_it_cannot_use_is_a_usage_error_before_any_change(change: Callable[[_Model], object] | None, flags: dict, message: str) -> None:
    """An option that can't go with another, or names nothing in the cluster, exits as a refusal or a failed restore, or once it has changed something."""
    assert _stopped_before_any_change(change, flags) == (2, [_NONE_RESTORED, f"FAIL {message}"])


@pytest.mark.parametrize(
    ("change", "flags", "message"),
    [
        pytest.param(_other_marker, {}, "refusing cluster whose environment marker is not ENV=env-00", id="cluster-marker"),
        pytest.param(_unbound(), {}, "demo/pending: unbound and no Deployment, StatefulSet or CronJob mounts it;"
                     " pass --node <node> to choose the node its volume lives on", id="no-workload-mounts-it"),
        pytest.param(_unbound(("deployment", {"nodeName": "node-a"}), ("cronjob", {})), {},
                     "demo/pending: the workloads that mount it ask for different placement; pass --node <node>", id="workloads-disagree"),
        pytest.param(lambda cluster: cluster.claim("lost", "lost", flux=None), {},
                     "demo/lost: no node matches this volume's rule: kubernetes.io/hostname In node-gone; pass --node <node> to make the"
                     " claim again and restore it there", id="node-gone-without-node"),
        pytest.param(lambda cluster: cluster.claim("lost", "lost", flux=None, backup="none"), {},
                     "demo/lost: no node matches this volume's rule: kubernetes.io/hostname In node-gone; pass --node <node> to make the"
                     " claim again (backup: none, so it binds where its pod next runs)", id="backup-none-node-gone-without-node"),
        # What would stop the restore with the app already down.
        pytest.param(_without("secret", "demo", "restic-drill"), {}, f"demo/drill: no Secret restic-drill{_ENROLL}", id="no-restic-secret"),
        pytest.param(_without("replicationsource", "demo", "drill"), {}, f"demo/drill: no ReplicationSource{_ENROLL}", id="bound-with-no-source"),
        pytest.param(_old_sources("drill"), {}, f"demo/drill: its ReplicationSource is an old claim's. {_renew('drill')}", id="an-old-claims-source"),
        pytest.param(_old_sources("drill", "other"), _ALL, f"demo/drill, demo/other: its ReplicationSource is an old claim's. {_renew('drill', 'other')}",
                     id="two-old-claims-sources-under-all"),
        pytest.param(lambda cluster: cluster.objects["pvc", "demo", "drill"]["metadata"].update(deletionTimestamp=_stamp(0)), {},
                     "demo/drill is being deleted: run this again once it has gone", id="a-claim-being-deleted"),
        pytest.param(_later_snapshots, {}, f"{_NOTHING_WRITTEN.replace(',', _NEWEST + ',', 1)}; "
                     + _NOTHING_WRITTEN.replace("drill", "other"), id="no-snapshot"),
        pytest.param(lambda cluster: (_later_snapshots(cluster), cluster.hold("ns-demo/pvc-drill", "ns-demo/pvc-other", "ns-x/pvc-gone")), _ALL,
                     "no snapshot as of its time for demo/drill, demo/other, so nothing was changed: run it again with --as-of <time>, or with"
                     " --accept-empty demo/drill,demo/other to go on with each as it is; no claim for ns-x/pvc-gone, which the rebuild hold"
                     " holds: --retire ns-x/pvc-gone if none will come", id="no-snapshot-under-all"),
        pytest.param(_made_again, {}, _ROLLS_BACK, id="newer-data"),
        pytest.param(_made_again, {"accept_empty": ["demo/drill"]}, _ROLLS_BACK, id="newer-data-accepted-empty"),
        pytest.param(_made_again, _ALL, _ROLLS_BACK, id="newer-data-under-all"),
        pytest.param(_made_again_beside_a_new_one, {}, f"{_ROLLS_BACK}; " + _NOTHING_WRITTEN.replace("drill", "other").replace(
            ",", " (its newest is of 2026-10-29T01:00:00Z),", 1), id="newer-data-beside-no-snapshot"),
        pytest.param(_made_again_beside_a_new_one, _ALL, f"{_ROLLS_BACK}; no snapshot as of its time for demo/other, so nothing was changed: run it"
                     " again with --as-of <time>, or with --accept-empty demo/other to go on with each as it is", id="newer-data-beside-no-snapshot-under-all"),
        pytest.param(_made_again_beside_a_new_one, {"accept_empty": ["demo/other"]}, _ROLLS_BACK, id="newer-data-beside-one-accepted-empty"),
        pytest.param(_job, {}, "demo/drill: Job migrate mounts it and hasn't finished: wait for it, or delete it", id="a-job-mounts-it"),
        pytest.param(_set_that_deletes, {}, "demo/data-db-0: StatefulSet db would delete it as restore scales the set down: set its"
                     " persistentVolumeClaimRetentionPolicy.whenScaled to Retain first", id="a-set-that-deletes-its-claims"),
        pytest.param(_of_another_core, {}, "demo: a restore stopped partway: finish it with core refs/tags/v9.0.0, which wrote its record",
                     id="another-cores-record"),
    ],
)  # fmt: skip
def test_refuses_before_any_change(change: Callable[[_Model], object], flags: dict, message: str) -> None:
    """A restore that can't go through finds out once it has changed something, leaves its snapshots pod behind, or exits as if it had failed partway."""
    assert _stopped_before_any_change(change, flags) == (3, [_NONE_RESTORED, f"REFUSE {message}"])


@pytest.mark.parametrize(
    ("as_of", "restored_as_of"),
    [
        pytest.param(None, _AS_OF, id="a-second-before-the-pvc"),
        pytest.param("2026-10-29T12:00:00Z", "2026-10-29T12:00:00Z", id="as-of-utc"),
        pytest.param("2026-10-29T13:00:00+01:00", "2026-10-29T12:00:00Z", id="as-of"),
    ],
)
def test_restore_stops_the_app_once_restores_each_claim_and_starts_it_last(as_of: str | None, restored_as_of: str) -> None:
    """restore starts an app between two of its claims, suspends what doesn't apply it, writes a claim other than in place from the right snapshot, resumes a source that holds a snapshot of the volume as it was, or leaves a workload, a destination or its record behind."""
    cluster = _drill(flux="kustomization")
    cluster.objects["pvc", "demo", "drill"]["spec"]["storageClassName"] = "local-path"
    cluster.add("pv", "", "pv-drill", metadata={"annotations": _PROVISIONED}, spec={})
    cluster.claim("extra")
    cluster.app("cronjob", "tidy", "extra")
    cluster.claim("scratch", backup="none")
    cluster.app("cronjob", "unrelated", "scratch")
    destinations: list[dict] = []
    cluster.on_tick = lambda cluster: destinations.extend(
        copy.deepcopy(obj) for (kind, *_), obj in cluster.objects.items() if kind == "replicationdestination")  # fmt: skip
    assert cluster.run(as_of=as_of) == 0
    assert (_changes(cluster), _record(cluster)) == ([
        _suspend(True), _suspend(True, "cronjob", "tidy", "demo"), _scale(0), _pause(), _write(), _pause("extra"), _write("extra"),
        _delete("replicationdestination", "restore-drill"), _delete("replicationdestination", "restore-extra"), *_resume(), *_resume("extra"),
        _scale(2), _suspend(False, "cronjob", "tidy", "demo"), _suspend(False),
    ], None)  # fmt: skip
    # The mover's cache on the claim's own class, and a backup's resources.
    assert destinations[0]["spec"] == {
        "trigger": destinations[0]["spec"]["trigger"],
        "restic": {"destinationPVC": "drill", "repository": "restic-drill", "copyMethod": "Direct", "enableFileDeletion": True,
                   "restoreAsOf": restored_as_of, "cacheStorageClassName": "local-path",
                   "moverTolerations": _DEDICATED, "moverResources": {"requests": {"cpu": "50m", "memory": "256Mi"}, "limits": {"cpu": "1", "memory": "256Mi"}}},
    }  # fmt: skip
    assert cluster.out == [*_lines("demo/drill", "demo/extra", as_of=restored_as_of), "SUMMARY restored=2 accepted=0 retired=0"]


@pytest.mark.parametrize(("data", "objects", "cache"), [
    pytest.param("live", {"pv/pv-drill": {"metadata": {"annotations": _PROVISIONED}}}, "fast", id="provisioned"),
    # Its class may provision elsewhere, but its backups' cache took the default class too.
    pytest.param("live", {"pv/pv-drill": {}, "storageclass/fast": {"provisioner": "example.com/disk"}}, None, id="made-by-hand"),
    pytest.param("none", {"storageclass/fast": {"provisioner": "example.com/disk"}}, "fast", id="unbound"),
    pytest.param("none", {"storageclass/fast": {"provisioner": "kubernetes.io/no-provisioner"}}, None, id="unbound-for-one-made-by-hand"),
    pytest.param("none", {}, None, id="unbound-its-class-gone"),
])  # fmt: skip
def test_a_movers_cache_takes_a_class_that_provisions(data: str, objects: dict, cache: str | None) -> None:
    """The mover of a volume made by hand waits for a cache its class never makes, with the app down; or a provisioned one's cache takes the default class, which its node may lack."""
    cluster = _drill(data)
    cluster.objects["pvc", "demo", "drill"]["spec"]["storageClassName"] = "fast"
    for key, body in objects.items():
        kind, name = key.split("/")
        cluster.add(kind, "", name, **body)
    cluster.pending.add("writer")
    written: list[dict] = []
    cluster.on_change = {_write(): lambda cluster: written.append(cluster.wrote["spec"]["restic"])}
    assert cluster.run() == 0
    assert [restic.get("cacheStorageClassName") for restic in written] == [cache]


@pytest.mark.parametrize(
    ("scope", "restored"),
    [
        pytest.param({}, ["demo/drill"], id="namespace"),
        pytest.param(_ALL, ["demo/drill", "other/keep"], id="all"),
    ],
)
def test_restore_takes_every_enrolled_pvc_in_scope(scope: dict, restored: list[str]) -> None:
    """restore skips a PVC marked backup: none and VolSync's own; --namespace keeps to its namespace."""
    cluster = _drill()
    cluster.claim("keep", namespace="other", flux=None)
    cluster.claim("scratch", flux=None, backup="none")
    cluster.add("pvc", "demo", "cache", metadata={"labels": {"app.kubernetes.io/created-by": "volsync"}}, spec={"volumeName": "pv-cache"})
    assert cluster.run(**scope) == 0
    assert cluster.out == [*_lines(*restored), f"SUMMARY restored={len(restored)} accepted=0 retired=0"]


def _source_job(cluster: _Model) -> None:
    """The mover Jobs of two sources: drill's, which still runs, and one VolSync has stopped."""
    for name, parallelism in (("drill", 1), ("keep", 0)):
        cluster.add("job", "demo", f"volsync-src-{name}", spec={"parallelism": parallelism}, metadata={
            "ownerReferences": [{"kind": "ReplicationSource", "name": name, "controller": True}]})  # fmt: skip


def _holders(cluster: _Model) -> None:
    """Pods that mount drill: running, not started, terminating (still running, or done), finished."""
    spec, going = {"volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "drill"}}]}, {"deletionTimestamp": "2026-10-29T00:00:00Z"}
    for name, metadata, status in (("app", {}, {"phase": "Running"}), ("starting", {}, {}), ("stopping", going, {"phase": "Running"}),
                                   ("old-mover", going, {"phase": "Succeeded"}), ("done", {}, {"phase": "Succeeded"})):  # fmt: skip
        cluster.add("pod", "demo", name, metadata=metadata, spec=spec, status=status)


_MOUNTED = "pods still mounted (app, starting, stopping, old-mover)"


@pytest.mark.parametrize(
    ("data", "backup", "change", "message"),
    [
        pytest.param("live", None, lambda cluster: setattr(cluster, "never_paused", True), "its ReplicationSource is not paused", id="source-never-pauses"),
        pytest.param("live", None, _source_job, "its ReplicationSource's mover Job still runs", id="mover-still-running"),
        pytest.param("live", None, _holders, _MOUNTED, id="a-pod-mounts-the-pvc"),
        pytest.param("none", None, _holders, _MOUNTED, id="unbound-and-mounted"),
        pytest.param("lost", None, _holders, _MOUNTED, id="its-node-gone-and-mounted"),
        pytest.param("lost", "none", _holders, _MOUNTED, id="its-node-gone-backup-none-and-mounted"),
    ],
)  # fmt: skip
def test_restore_writes_nothing_until_the_claim_is_free(data: str, backup: str | None, change: Callable[[_Model], None], message: str) -> None:
    """restore writes a destination, or deletes a claim whose node is gone, while the source isn't paused or its mover or a pod still mounts the claim; or its stop says more than how to finish it."""
    cluster = _drill(data, app=False, backup=backup)
    change(cluster)
    assert cluster.run(**(_NODE if data != "live" else {})) == 1
    assert _changes(cluster) == ([] if backup else [_pause()])
    assert cluster.out[-3:] == [_NONE_RESTORED, f"FAIL demo/drill: not ready to restore: {message}", _STOPPED]


@pytest.mark.parametrize(
    ("knobs", "message", "said"),
    [
        pytest.param({"mover_log": _NO_SNAPSHOT_LOG}, _NOTHING_WRITTEN, [], id="no-snapshot"),
        # What VolSync stores when it can't read the mover's pod.
        pytest.param({"mover_log": ""}, "demo/drill: mover log has no restore result", [_STOPPED], id="empty-mover-log"),
        pytest.param({"never_done": True}, "demo/drill: ReplicationDestination did not finish: latest mover no mover result yet", [_STOPPED],
                     id="destination-never-finishes"),
    ],
)  # fmt: skip
def test_a_restore_that_fails_after_writing_leaves_the_app_stopped_for_a_rerun(knobs: dict, message: str, said: list[str]) -> None:
    """A restore whose mover did nothing, didn't say or didn't end prints PASS, starts the app or resumes its backups; or the same command doesn't finish it."""
    cluster = _drill()
    for name, value in knobs.items():
        setattr(cluster, name, value)
    assert cluster.run() == 1
    assert cluster.out == ["pause demo/drill", f"restore demo/drill as-of {_AS_OF}", _NONE_RESTORED, f"FAIL {message}", *said]
    assert _changes(cluster) == [_scale(0), _pause(), _write()]
    cluster.mover_log, cluster.never_done = _RESTORED_LOG, False
    cluster.written.clear()
    assert cluster.run(as_of="2026-10-28T12:00:00Z" if not said else None) == 0
    assert (cluster.left(), cluster.out[-1]) == ([], _ONE_RESTORED)


@pytest.mark.parametrize("scope", [pytest.param({}, id="namespace"), pytest.param(_ALL, id="all-under-a-hold")])
def test_a_claim_with_no_snapshot_goes_on_as_it_is_once_accepted(scope: dict) -> None:
    """--accept-empty doesn't let a restore past a claim with no snapshot, up front or once its mover has found none; or a hold stays for it."""
    cluster = _drill()
    cluster.snapshots, cluster.mover_log = {"ns-demo/pvc-drill": []}, _NO_SNAPSHOT_LOG
    cluster.given_up = True  # its backups resume as it is
    if scope:
        _hold_drill(cluster)
    assert cluster.run(**scope, accept_empty=["demo/drill"]) == 0
    assert cluster.out == ["pause demo/drill", f"restore demo/drill as-of {_AS_OF}", "ACCEPT empty demo/drill", *(["HOLD lifted"] if scope else []),
                           "SUMMARY restored=0 accepted=1 retired=0"]  # fmt: skip
    assert (cluster.data["demo", "drill"], cluster.left()) == ("live", [])


@pytest.mark.parametrize("scope", [pytest.param({}, id="namespace"), pytest.param(_ALL, id="all")])
@pytest.mark.parametrize("as_of", ["2026-10-28T12:00:00Z", "2026-10-29T02:30:00Z"])
def test_as_of_says_which_backup_goes_over_newer_data(scope: dict, as_of: str) -> None:
    """restore refuses a claim with backups from before it was made and since even with --as-of, whichever it names."""
    cluster = _drill()
    _made_again(cluster)
    assert cluster.run(**scope, as_of=as_of) == 0
    assert (cluster.last, cluster.left()) == ({("demo", "drill"): as_of}, [])


@pytest.mark.parametrize("scope", [pytest.param({}, id="namespace"), pytest.param(_ALL, id="all")])
def test_as_of_leaves_an_accepted_claim_as_it_is(scope: dict) -> None:
    """--as-of, which a claim made again needs, puts an older backup over the claim beside it that --accept-empty names."""
    cluster = _drill()
    _made_again(cluster)
    cluster.claim("other", flux=None, want=False)
    assert cluster.run(**scope, as_of="2026-10-28T12:00:00Z", accept_empty=["demo/other"]) == 0
    assert (cluster.last, cluster.data["demo", "other"], cluster.left()) == ({("demo", "drill"): "2026-10-28T12:00:00Z"}, "live", [])
    assert (cluster.out[0], cluster.out[-1]) == ("ACCEPT demo/other as it is", "SUMMARY restored=1 accepted=1 retired=0")


def test_an_accepted_claim_whose_node_is_gone_is_restored_as_of_its_time() -> None:
    """--accept-empty with --as-of leaves a claim on a node that is gone, where its app can't start."""
    cluster = _drill()
    cluster.claim("lost", "lost", flux=None)
    assert cluster.run(**_NODE, as_of=_AS_OF, accept_empty=["demo/lost"]) == 0
    assert cluster.last == {("demo", "lost"): _AS_OF}


def test_a_backup_since_the_stop_does_not_refuse_the_re_run() -> None:
    """A stopped restore can't be finished by running it again once a backup its claim's schedule had begun ends."""
    cluster = _drill()
    cluster.stop_before = _write()
    assert cluster.run() == "stopped"
    cluster.stop_before = None
    _made_again(cluster)
    assert cluster.run() == 0
    assert cluster.left() == []


def test_a_claim_that_came_since_a_stopped_all_keeps_its_newer_data() -> None:
    """restore --all, run again, puts an older backup over the newer data of a claim made again since it stopped, or can't finish for it."""
    cluster = _drill()
    cluster.stop_before = _write()
    assert cluster.run(**_ALL) == "stopped"
    cluster.stop_before = None
    cluster.claim("late", namespace="other", flux=None, want=False)
    cluster.snapshots["ns-other/pvc-late"] = ["2026-10-28T01:00:00Z", "2027-01-01T01:00:00Z"]
    assert cluster.run(**_ALL) == 0
    assert "other/late came since that restore began, and has newer backups than the claim: left as it is" in cluster.out
    assert (set(cluster.last), cluster.data["other", "late"], cluster.left()) == ({("demo", "drill")}, "live", [])


def test_restore_all_on_an_empty_env_is_a_clean_no_op() -> None:
    """restore --all on a fresh env (no hold, no PVC) says so, exits 0 and changes nothing."""
    cluster = _Model()
    assert cluster.run(**_ALL) == 0
    assert (cluster.out, cluster.changes) == (["nothing to restore: no rebuild hold and no PVC", _NONE_RESTORED], [])


_PLACED = {
    "nodeSelector": {"disk": "fast"},
    "affinity": {
        "nodeAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": {
                "nodeSelectorTerms": [
                    {"matchExpressions": [{"key": "zone", "operator": "In", "values": ["a"]}]}
                ]
            }
        }
    },
    "tolerations": [{"key": "dedicated", "operator": "Exists", "effect": "NoSchedule"}],
}
_LOW = {**_PLACED, "priorityClassName": "low"}
# _PLACED as VolSync's mover takes it: the nodeSelector joins the required node term.
_MOVER_PLACED = {
    "affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [
        {"matchExpressions": [{"key": "zone", "operator": "In", "values": ["a"]},
                              {"key": "disk", "operator": "In", "values": ["fast"]}]}]}}},
    "tolerations": _PLACED["tolerations"],
}  # fmt: skip


# VolSync takes tolerations from a running app's pod, and restore has stopped it.
_DEDICATED = [{"key": "node-role.jarvis.io/dedicated", "operator": "Exists", "effect": "NoSchedule"}]


def _pinned(node: str) -> dict:
    """The placement on a node the operator named, matched by name whatever its taints."""
    term = {"matchFields": [{"key": "metadata.name", "operator": "In", "values": [node]}]}
    return {"affinity": {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [term]}}},
            "tolerations": [{"operator": "Exists"}]}  # fmt: skip


@pytest.mark.parametrize(
    ("kind", "template", "node", "placement"),
    [
        pytest.param("deployment", _PLACED, None, _MOVER_PLACED, id="deployment"),
        pytest.param("statefulset", _PLACED, None, _MOVER_PLACED, id="statefulset"),
        pytest.param("cronjob", _PLACED, None, _MOVER_PLACED, id="cronjob"),
        pytest.param("deployment", {"nodeSelector": {"disk": "fast"}}, None, {"affinity": {"nodeAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [
                {"matchExpressions": [{"key": "disk", "operator": "In", "values": ["fast"]}]}]}}}}, id="node-selector-only"),
        pytest.param("deployment", {"tolerations": _PLACED["tolerations"]}, None, {"tolerations": _PLACED["tolerations"]},
                     id="tolerations-only"),
        # The mover is VolSync's own pod, which admission lets in at any class.
        pytest.param("deployment", _LOW, None, _MOVER_PLACED, id="priority-class-not-copied"),
        pytest.param("deployment", {"nodeName": "node-b"}, None, _pinned("node-b"), id="pinned-by-node-name"),
        pytest.param("deployment", _PLACED, "node-b", _pinned("node-b"), id="node-wins"),
    ],
)  # fmt: skip
def test_mover_placement_comes_from_the_workload_or_the_node(
    kind: str, template: dict, node: str | None, placement: dict
) -> None:
    """An unbound PVC's restore mover ignores --node or its workload's nodeSelector or nodeName, so local-path makes its volume elsewhere."""
    cluster = _Model()
    cluster.add(kind, "demo", kind, spec=_mounting(kind, template)["spec"])
    assert restore_tool.mover_placement(cluster.kubectl, "demo", "pending", node) == placement


@pytest.mark.parametrize(("template", "node", "placed"), [
    pytest.param(_PLACED, "node-a", _pinned("node-a"), id="node"), pytest.param(_PLACED, None, _MOVER_PLACED, id="its-workload"),
    # Its volume would be made on a dedicated node, where its workload can't run.
    pytest.param({"affinity": _MOVER_PLACED["affinity"]}, None, {"affinity": _MOVER_PLACED["affinity"]}, id="its-workload-tolerates-nothing"),
])  # fmt: skip
def test_only_an_unbound_pvcs_mover_is_placed(template: dict, node: str | None, placed: dict) -> None:
    """An unbound PVC's mover lands off --node, or away from the workload that mounts it, in any namespace of --all; or a bound one's is moved off its volume."""
    cluster = _drill()
    for namespace in ("demo", "other"):
        cluster.claim("pending", "none", namespace=namespace, flux=None)
        cluster.add("deployment", namespace, "waiting", spec=_mounting("deployment", template)["spec"])
    cluster.pending.add("waiting")
    movers: dict[str, dict] = {}
    cluster.on_tick = lambda cluster: movers.update({
        f"{namespace}/{name}": {key: value for key, value in obj["spec"]["restic"].items() if key in ("moverAffinity", "moverTolerations")}
        for (kind, namespace, name), obj in cluster.objects.items() if kind == "replicationdestination"})  # fmt: skip
    assert cluster.run(**_ALL, node=node) == 0
    unbound = {f"mover{key.title()}": value for key, value in placed.items()}
    assert movers == {"demo/restore-drill": {"moverTolerations": _DEDICATED}, "demo/restore-pending": unbound, "other/restore-pending": unbound}


def test_node_is_checked_and_said_to_be_unused_when_every_pvc_is_bound() -> None:
    """--node goes unchecked, or unsaid, when nothing needs it."""
    cluster = _drill()
    assert cluster.run(**_ALL, **_NODE) == 0
    assert cluster.out == ["node node-a: no PVC needed it", *_lines("demo/drill"), _ONE_RESTORED]


def test_a_pvc_unbound_after_the_plan_fails_unplaced() -> None:
    """restore binds a PVC that came unbound after its checks wherever its mover lands."""
    cluster = _drill()

    def unbind(cluster: _Model) -> None:
        cluster.objects["pvc", "demo", "drill"]["spec"]["volumeName"] = ""

    cluster.on_change = {_scale(0): unbind}
    assert cluster.run() == 1
    assert cluster.out == ["pause demo/drill", _NONE_RESTORED, "FAIL demo/drill: was bound when selected and is unbound now", _STOPPED]


def _volume(*terms: list[tuple[str, str, list[str]]]) -> dict:
    """A volume's spec, whose node rule is these terms."""
    return {"nodeAffinity": {"required": {"nodeSelectorTerms": [
        {"matchExpressions": [{"key": key, "operator": operator, "values": values} for key, operator, values in term]} for term in terms]}}}


_HOST = "kubernetes.io/hostname"


@pytest.mark.parametrize(
    ("rule", "gone"),
    [
        pytest.param([[(_HOST, "In", ["node-gone"])]], f"{_HOST} In node-gone", id="its-node-is-gone"),
        pytest.param([[(_HOST, "In", ["node-gone", "host-b"])]], None, id="one-of-its-nodes-is-left"),
        pytest.param([[(_HOST, "In", ["host-b"])]], None, id="its-node-is-there"),
        # A driver labels a node only once it registers there, and names it by the node's name or by its own key.
        pytest.param([[("topology.example.com/node", "In", ["node-b"])]], None, id="its-node-is-back-and-not-labelled-yet"),
        pytest.param([[("topology.example.com/node", "In", ["node-gone"])]], "topology.example.com/node In node-gone", id="another-drivers-key"),
        pytest.param([[("zone", "In", ["b"]), ("disk", "Exists", [])]], "zone In b and disk Exists", id="half-a-term-is-not-enough"),
        pytest.param([[("zone", "In", ["b"])], [("zone", "In", ["a"])]], None, id="either-term-will-do"),
        pytest.param([[("zone", "NotIn", ["a"])], [("zone", "DoesNotExist", [])]], None, id="a-node-without-the-label"),
        pytest.param([[("size", "Gt", ["3"])]], None, id="an-operator-not-read"),
        pytest.param([], None, id="not-pinned"),
    ],
)  # fmt: skip
def test_a_claim_is_stranded_only_when_no_node_meets_its_volumes_rule(rule: list, gone: str | None) -> None:
    """restore takes a claim on a live node, or an unpinned one, for one whose node is gone, or misses one that is, whatever key its storage driver pins by."""
    cluster = _Model()
    cluster.objects["node", "", "node-a"]["metadata"]["labels"] |= {"zone": "a", "disk": "fast"}
    cluster.add("node", "", "node-b", metadata={"labels": {_HOST: "host-b"}})
    cluster.objects["pv", "", "pv-old"]["spec"] = _volume(*rule)
    claims = [{"metadata": {"namespace": "demo", "name": "drill"}, "spec": {"volumeName": "pv-old"}}]
    assert restore_tool.stranded(cluster.kubectl, claims) == ({("demo", "drill"): gone} if gone else {})


@pytest.mark.parametrize(("backup", "stop"), [
    pytest.param(None, None, id="backed-up"), pytest.param("none", None, id="backup-none"),
    pytest.param(None, "create PersistentVolumeClaim demo/drill", id="stopped-before-the-create"),
])  # fmt: skip
def test_a_claim_whose_node_is_gone_is_made_again_as_it_was(backup: str | None, stop: str | None) -> None:
    """restore deletes a claim before its writers stop, makes it again while Kyverno still holds what it made from the old one, keeps the old volume or loses the claim's own fields, also once a stop came between; or it restores a backup: none one."""
    cluster = _drill("lost", flux="kustomization", backup=backup)
    claim = cluster.objects["pvc", "demo", "drill"]
    # A value YAML leaves unquoted, and kubectl reads as a number.
    claim["metadata"]["labels"]["commit"] = "1234e56"
    claim["metadata"]["annotations"] = {**claim["metadata"].get("annotations", {}), "pv.kubernetes.io/bind-completed": "yes", "note": "kept",
                                        "volume.kubernetes.io/selected-node": "node-gone"}  # fmt: skip
    claim["metadata"] |= {"finalizers": ["kubernetes.io/pvc-protection"], "ownerReferences": [{"kind": "App", "name": "demo"}]}
    claim |= {"spec": {**claim["spec"], "storageClassName": "local-path", "accessModes": ["ReadWriteOnce"]}, "status": {"phase": "Bound"}}
    made: list[dict] = []
    cluster.on_change = {"create PersistentVolumeClaim demo/drill": lambda cluster: made.append(cluster.wrote)}
    if stop:
        cluster.stop_before = stop
        assert cluster.run(**_NODE) == "stopped"
        cluster.stop_before = None
    assert cluster.run(**(_NODE if not stop else {})) == 0
    labels = {**_owned("kustomization", "demo"), "commit": "1234e56"}
    assert made == [{"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {
        "name": "drill", "namespace": "demo", "labels": labels, "annotations": {"note": "kept", "backup": backup or "paused"}},
        "spec": {"storageClassName": "local-path", "accessModes": ["ReadWriteOnce"]}}]  # fmt: skip
    assert cluster.managers["pvc", "demo", "drill"] == "jarvis-restore"
    if backup:
        assert _changes(cluster) == [_suspend(True), _scale(0), _delete_claim(), "create PersistentVolumeClaim demo/drill",
                                     _scale(2), _suspend(False)]  # fmt: skip
        assert cluster.out == ["demo/drill: no node matches this volume's rule: kubernetes.io/hostname In node-gone", "remake demo/drill",
                               "PASS demo/drill: backup: none, nothing to restore", _NONE_RESTORED]  # fmt: skip
    else:
        cluster.between(1)
        # As of the record: the claim itself was made before every backup.
        assert (cluster.left(), cluster.last["demo", "drill"] > "2026-10-29T06:00") == ([], True)


def test_a_claim_made_again_can_be_made_again() -> None:
    """A claim a stopped restore made again, whose new node goes too, can't be restored, or not on a third; or the run waits for a mover on a node that's gone."""
    cluster = _drill("lost")
    cluster.add("node", "", "node-b")
    cluster.stop_before = _write()
    assert cluster.run(**_NODE) == "stopped"
    cluster.objects["pvc", "demo", "drill"]["spec"]["volumeName"], cluster.data["demo", "drill"] = "pv-old", "lost"
    cluster.kyverno("demo", "drill")
    del cluster.objects["node", "", "node-a"]
    cluster.stop_before = None
    assert cluster.run() == 3
    assert cluster.out[-1] == ("REFUSE demo/drill: no node matches this volume's rule: kubernetes.io/hostname In node-gone; pass --node <node> to make"
                               " the claim again and restore it there")
    assert cluster.run(node="node-b") == 0
    cluster.between(1)
    assert cluster.left() == []


def test_a_claim_made_since_the_plan_is_not_deleted() -> None:
    """restore deletes a claim whose node is gone by name alone, and with it one its owner has just made in its place."""
    cluster = _drill("lost")

    def replaced(cluster: _Model) -> None:
        cluster.claim("drill", flux=None)

    cluster.on_change = {_scale(0): replaced}
    assert cluster.run(**_NODE) == 0
    assert (cluster.left(), _delete_claim() in cluster.changes) == ([], False)


def test_a_delete_names_the_claims_uid() -> None:
    """A run that was frozen just before it deletes a lost claim deletes the one another run has restored since."""
    cluster = _drill("lost", app=False)
    delete = _Model.answer

    def answer(argv: list[str], input: str | None) -> CompletedProcess[str]:
        if "--raw" in argv:
            cluster.delete(("pvc", "demo", "drill"))
            cluster.claim("drill", flux=None)
        return delete(cluster, argv, input)

    cluster.answer = answer  # type: ignore[method-assign]
    assert cluster.run(**_NODE) == 1
    assert (cluster.out[-2], ("pvc", "demo", "drill") in cluster.objects) == (
        "FAIL delete pvc demo/drill: Error from server (Conflict): Precondition failed: UID", True)


@pytest.mark.parametrize(("node", "again"), [pytest.param("node-b", True, id="another"), pytest.param(None, False, id="the-same")])
def test_node_on_a_re_run_moves_the_claims_mover(node: str | None, again: bool) -> None:
    """A re-run waits on for a mover that can't start on the node the stopped run was given, whatever --node it's given; or it throws a good one away."""
    cluster = _drill("none", app=False)
    cluster.add("node", "", "node-b")
    cluster.stop_when = ("replicationdestination", "demo", "restore-drill")
    assert cluster.run(**_NODE) == "stopped"
    cluster.stop_when = None
    cluster.objects["pvc", "demo", "drill"]["spec"]["volumeName"] = ""
    if again:
        cluster.movers.clear()  # its pod never got to start
        cluster.written.clear()
    else:
        cluster.on_tick = lambda cluster: cluster.objects["pvc", "demo", "drill"]["spec"].update(volumeName="pv-drill")
    movers: list[dict] = []
    cluster.on_change = {_write(): lambda cluster: movers.append(cluster.wrote["spec"]["restic"])}
    assert cluster.run(node=node) == 0
    assert [mover["moverAffinity"] for mover in movers] == ([_pinned("node-b")["affinity"]] if again else [])
    cluster.between(1)
    assert cluster.left() == []


@pytest.mark.parametrize(("scope", "restored"), [
    pytest.param({}, ["drill", "new"], id="namespace"), pytest.param(_ALL, ["drill", "kept", "new"], id="all"),
])  # fmt: skip
def test_node_leaves_a_claim_that_needs_no_node(scope: dict, restored: list[str]) -> None:
    """restore --namespace --node restores a claim on a node still there, leaves out an unbound one, or makes VolSync's own claim again; or restore --all (a rebuild) leaves one out."""
    cluster = _drill("lost")
    cluster.claim("kept", flux=None)
    cluster.claim("new", "none", flux=None)
    cluster.add("pvc", "demo", "cache", metadata={"labels": {"app.kubernetes.io/created-by": "volsync"}}, spec={"volumeName": "pv-old"})
    assert cluster.run(**scope, **_NODE) == 0
    assert sorted(name for _, name in cluster.last) == restored
    assert ("left as they are, on a node still there: demo/kept" in cluster.out) == (not scope)
    assert not scope or cluster.left() == []


@pytest.mark.parametrize(
    ("hold", "flags", "rc", "lines", "changes"),
    [
        pytest.param(["ns-demo/pvc-drill"], {}, 0,
                     ["HOLD still set; backup=paused remains until jarvis restore --all lifts it", _ONE_RESTORED],
                     [_suspend(False)], id="namespace-restore"),
        pytest.param(["ns-demo/pvc-drill", "ns-ghost/pvc-gone"], _ALL, 1,
                     ["HOLD kept: no PVC for ns-ghost/pvc-gone", _ONE_RESTORED,
                      "FAIL rebuild hold kept, and backups stay paused: run jarvis restore --all again once each has its claim, or with"
                      " --retire for one that never will"], [_suspend(False)], id="a-repo-has-no-pvc"),
        pytest.param(["ns-demo/pvc-drill", "ns-demo/pvc-scratch"], _ALL, 0, ["HOLD lifted", _ONE_RESTORED],
                     [_LIFT, *_resume(), _suspend(False)], id="every-repo-restored-or-backup-none"),
        pytest.param(["ns-demo/pvc-drill", "ns-ghost/pvc-gone"], {**_ALL, "retire": ["ns-ghost/pvc-gone"]}, 0,
                     ["HOLD retired ns-ghost/pvc-gone", "HOLD lifted", "SUMMARY restored=1 accepted=0 retired=1"],
                     [_LIFT, *_resume(), _suspend(False)], id="the-rest-retired"),
    ],
)  # fmt: skip
def test_hold_stays_until_restore_all_restores_or_retires_every_repo(
    hold: list[str], flags: dict, rc: int, lines: list[str], changes: list[str]
) -> None:
    """A source, or the Kustomization that applies its claim, resumes before restore --all has lifted the hold; the hold goes with a repository unsettled, or stays with none; or a kept hold leaves the app's Kustomization suspended."""
    cluster = _drill(flux="kustomization")
    cluster.claim("scratch", flux=None, backup="none")
    cluster.hold(*hold)
    assert cluster.run(**flags) == rc
    assert cluster.out == [*_lines("demo/drill"), *lines]
    assert _changes(cluster) == [_suspend(True), _scale(0), _pause(), _write(), _delete("replicationdestination", "restore-drill"), _scale(2), *changes]


def test_a_hold_stays_for_a_claim_that_came_as_restore_ran() -> None:
    """restore --all lifts the hold over a claim that is there and was never restored."""
    cluster = _drill()
    cluster.hold("ns-demo/pvc-drill", "ns-late/pvc-data")
    cluster.on_change = {_write(): lambda cluster: cluster.claim("data", "none", namespace="late", flux=None)}
    assert cluster.run(**_ALL) == 1
    assert "HOLD kept: ns-late/pvc-data is not restored yet" in cluster.out
    assert cluster.held_back()


def test_a_source_that_does_not_come_back_fails_with_the_way_out() -> None:
    """restore passes with a source that is missing, still paused or an old claim's, holds up another namespace for it, or doesn't say how to mend it."""
    cluster = _drill()
    cluster.claim("keep", namespace="other", flux=None)
    cluster.on_change = {_resume()[1]: lambda cluster: cluster.objects["replicationsource", "demo", "drill"]["metadata"]["labels"].update(
        {"generate.kyverno.io/trigger-uid": "old"})}  # fmt: skip
    assert cluster.run(**_ALL) == 1
    assert cluster.out[-1] == (
        f"FAIL demo/drill: its data is back, but its backups aren't: its ReplicationSource is an old claim's. {_renew('drill')}")
    assert (_record(cluster) is None, _record(cluster, "other")) == (False, None)
    source = cluster.objects["replicationsource", "demo", "drill"]
    source["metadata"]["labels"]["generate.kyverno.io/trigger-uid"] = cluster.objects["pvc", "demo", "drill"]["metadata"]["uid"]
    source["spec"]["paused"] = True
    for broken, waiting in ((lambda cluster: cluster.objects["replicationsource", "demo", "drill"]["spec"].update(paused=True), "its ReplicationSource is still paused"),
                            (lambda cluster: cluster.objects.pop(("replicationsource", "demo", "drill")), "Kyverno has not made its ReplicationSource")):
        cluster.on_change = {_resume()[1]: broken}
        assert cluster.run() == 1
        assert f"its backups aren't: {waiting}. Run" in cluster.out[-1]
    cluster.kyverno("demo", "drill")
    began = cluster.objects["configmap", "kube-system", "jarvis-restore-demo"]["data"]["started"]
    assert cluster.run() == 0
    assert (cluster.out, _record(cluster)) == ([
        f"demo: going on with the restore that began at {began} on laptop: every claim is back, so this run only finishes it", _NONE_RESTORED], None)


def test_restore_stops_the_statefulset_whose_claim_template_made_the_pvc() -> None:
    """A StatefulSet whose claim template made the PVC keeps running through the restore, or a set that only resembles it is stopped."""
    cluster = _Model()
    cluster.claim("data-db-0", flux=None)
    for name, replicas in (("db", 3), ("db-0", 1)):
        cluster.add("statefulset", "demo", name, spec={"replicas": replicas, "template": {"spec": {"volumes": []}},
                                                       "volumeClaimTemplates": [{"metadata": {"name": "data"}}]})  # fmt: skip
    assert cluster.run() == 0
    assert [change for change in _changes(cluster) if change.startswith("scale")] == [_scale(0, "statefulset db"), _scale(3, "statefulset db")]


def test_a_restores_record_holds_its_whole_plan_before_the_first_change() -> None:
    """A stopped restore's record misses what the same command, or whoever finds it, needs: its run, host, core and command, each claim whole, what it stopped; or it outlives its namespace."""
    cluster = _drill("lost", flux="kustomization")
    claim = copy.deepcopy(cluster.objects["pvc", "demo", "drill"])
    cluster.stop_before = _suspend(True)
    assert cluster.run(**_NODE) == "stopped"
    record = _record(cluster)
    assert record is not None and _changes(cluster) == []
    assert (record["metadata"]["labels"], record["metadata"]["ownerReferences"]) == ({"restore.jarvis.io/namespace": "demo"}, [
        {"apiVersion": "v1", "kind": "Namespace", "name": "demo", "uid": cluster.objects["namespace", "", "demo"]["metadata"]["uid"]}])  # fmt: skip
    assert {key: value for key, value in record["data"].items() if key not in ("run", "started", "plan")} == {
        "format": "1", "core": "refs/tags/v0.2.0", "host": "laptop", "command": "--namespace demo"}  # fmt: skip
    assert json.loads(record["data"]["plan"]) == {
        "claims": {"drill": {"claim": {"apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {
            "name": "drill", "namespace": "demo", "labels": claim["metadata"]["labels"]}, "spec": {}}, "uid": claim["metadata"]["uid"],
            "asOf": None, "backedUp": True, "acceptEmpty": False, "done": False, "started": False, "lost": True,
            "state": "untouched"}},
        "node": "node-a", "every": False, "given_up": False, "retired": [], "replicas": {"deployment/writer": 2}, "cronjobs": [],
        "flux": [["kustomization", "flux-system", "demo"]]}  # fmt: skip


def test_a_second_restore_takes_over_the_first() -> None:
    """A second restore doesn't take a running one over, or say whose it was; or the first goes on beside it."""
    cluster = _drill()
    first: list[str] = []

    def second(cluster: _Model) -> None:
        first.append(cluster.objects["configmap", "kube-system", "jarvis-restore-demo"]["data"]["started"])
        assert cluster.run() == 0
        first.extend(cluster.out)
        cluster.changes.append("the first run goes on")

    cluster.on_change = {_write(): second}
    assert cluster.run() == 1
    assert first[1:] == [f"demo: going on with the restore that began at {first[0]} on laptop", "pause demo/drill",
                         f"restore demo/drill as-of {_AS_OF}, going on with its mover", f"PASS restore demo/drill: {_MOVER_LINE}", _ONE_RESTORED]  # fmt: skip
    assert cluster.out[-1] == ("FAIL demo: this restore's record is gone, with its namespace or as another run finished it, so this one changes"
                               " nothing more")
    assert (cluster.changes[-1], cluster.left()) == ("the first run goes on", [])


@pytest.mark.parametrize("last", [
    pytest.param(_scale(0), id="app-stopped"), pytest.param(_pause(), id="paused"), pytest.param(_write(), id="mover-running"),
    pytest.param(_delete("replicationdestination", "restore-drill"), id="settled"), pytest.param(_scale(2), id="app-started"),
])  # fmt: skip
def test_a_run_whose_record_is_taken_changes_nothing_more(last: str) -> None:
    """A run goes on changing the cluster once another has taken its record."""
    cluster = _drill(flux="kustomization")

    def taken(cluster: _Model) -> None:
        cluster.objects["configmap", "kube-system", "jarvis-restore-demo"]["data"]["run"] = "theirs"
        cluster.version += 1
        cluster.objects["configmap", "kube-system", "jarvis-restore-demo"]["metadata"]["resourceVersion"] = str(cluster.version)

    cluster.on_change = {last: taken}
    assert cluster.run() == 1
    assert (cluster.changes[-1], cluster.out[-1]) == (last, "FAIL demo: another restore took over, so this one changes nothing more")


@pytest.mark.parametrize(("before", "said"), [
    pytest.param("create Pod platform-backups/jarvis-restore-snapshots", [], id="nothing-changed-yet"),
    pytest.param(_scale(0), [_STOPPED], id="partway"),
    pytest.param(_scale(2), [f"PASS restore demo/drill: {_MOVER_LINE}", _STOPPED], id="data-back-app-stopped"),
])  # fmt: skip
def test_a_stop_prints_one_line(before: str, said: list[str]) -> None:
    """Ctrl-C doesn't say how to finish the restore, or says so of one that changed nothing."""
    cluster = _drill()
    cluster.stop_before = before
    assert cluster.run() == "stopped"
    assert cluster.out[-len(said) :] == said if said else cluster.out == []


@pytest.mark.parametrize(("stop", "holds"), [
    pytest.param("create PersistentVolumeClaim demo/b-lost", "made again, empty", id="deleted-and-not-made-again"),
    pytest.param(_write("b-lost"), "made again, empty", id="no-mover-yet"),
    pytest.param(_pause("c-next"), "restored", id="restored"),
    pytest.param(None, "half restored", id="its-mover-running"),
])  # fmt: skip
@pytest.mark.parametrize("ends", [pytest.param({"give_up": True}, id="same-command"), pytest.param({}, id="without-the-flag")])
def test_give_up_says_what_each_claim_holds(stop: str | None, holds: str, ends: dict) -> None:
    """--give-up calls a claim restored that isn't, or leaves the app down, a claim it had deleted missing, a mover writing or, without a hold, a record; or, stopped, it ends as a finished restore or restores the rest."""
    cluster = _Model()
    for name, data in (("a-done", "live"), ("b-lost", "lost"), ("c-next", "live")):
        cluster.claim(name, data)
        cluster.app("deployment", f"app-{name}", name)
    cluster.stop_before = stop
    cluster.stop_when = None if stop else ("replicationdestination", "demo", "restore-b-lost")
    assert cluster.run(**_ALL, **_NODE) == "stopped"
    cluster.stop_before, cluster.stop_when, cluster.given_up = _scale(2, "deployment app-a-done"), None, True
    assert cluster.run(give_up=True) == "stopped"
    cluster.stop_before = None
    assert cluster.run(**ends) == 0
    assert cluster.out[-4:] == ["LEFT demo/a-done: restored", f"LEFT demo/b-lost: {holds}", "LEFT demo/c-next: untouched", _NONE_RESTORED]
    cluster.between(1)
    assert (cluster.left(), _record(cluster)) == ([], None)


def test_a_read_that_fails_while_restore_waits_is_not_yet() -> None:
    """One failed read during a wait ends the restore with the app down."""
    cluster = _drill()
    failed: list[str] = []

    def kubectl(args: Sequence[str], input: str | None = None) -> CompletedProcess[str]:
        if args[:2] == ["get", "replicationdestination"] and cluster.movers and len(failed) < 2:
            failed.append(args[2])
            return completed(args, returncode=1, stderr="Unable to connect to the server: lost")
        return _Model.kubectl(cluster, args, input)

    cluster.kubectl = kubectl  # type: ignore[method-assign]
    assert cluster.run() == 0
    assert (len(failed), cluster.left()) == (2, [])


def test_a_workload_gone_since_the_stop_is_left_out() -> None:
    """A workload or Kustomization removed after a stop fails every re-run."""
    cluster = _drill(flux="kustomization")
    cluster.stop_before = _write()
    assert cluster.run() == "stopped"
    cluster.stop_before = None
    for key in (("deployment", "demo", "writer"), ("kustomization", "flux-system", "demo")):
        del cluster.objects[key]
    cluster.git.clear()
    assert cluster.run() == 0
    assert [line for line in cluster.out if "gone" in line] == [
        "kustomization flux-system/demo is gone since, so it is left out", "deployment demo/writer is gone since, so it is left out"]
    assert cluster.left() == []


@pytest.mark.parametrize(("stop", "kept"), [
    pytest.param(_write(), True, id="others-to-restore"), pytest.param(_delete("configmap", "jarvis-restore-demo", "kube-system"), False, id="others-restored"),
])  # fmt: skip
def test_a_namespace_finished_by_itself_stays_finished_for_restore_all(stop: str, kept: bool) -> None:
    """--namespace, run to finish one namespace of a stopped --all, drops its record while others are unfinished, so the next --all rolls it back; or keeps it for good."""
    cluster = _drill()
    cluster.claim("keep", namespace="other", flux=None)
    cluster.app("deployment", "writer", "keep", namespace="other", flux=None)
    cluster.stop_before = stop
    assert cluster.run(**_ALL) == "stopped"
    cluster.stop_before = None
    assert cluster.run() == 0
    assert (cluster.data["demo", "drill"], _record(cluster) is not None) == ("used", kept)
    assert ("demo: its record stays until jarvis restore --all has finished the other namespaces" in cluster.out) == kept
    assert cluster.run(**_ALL) == 0
    cluster.between(1)
    assert (cluster.left(), cluster.out[-1]) == ([], _ONE_RESTORED if kept else _NONE_RESTORED)


def _kept_hold() -> _Model:
    """demo/drill restored and its app running, under a hold that waits for late/c."""
    cluster = _drill()
    cluster.hold("ns-demo/pvc-drill", "ns-late/pvc-c")
    assert cluster.run(**_ALL) == 1
    assert cluster.data["demo", "drill"] == "used"
    cluster.claim("c", "none", namespace="late", flux=None)
    cluster.app("deployment", "reader", "c", namespace="late", flux=None)
    return cluster


def test_a_held_claim_with_no_snapshot_still_stops_restore_all() -> None:
    """restore --all, run again, passes by a claim with no snapshot that the hold waits for, and lifts the hold over it."""
    cluster = _kept_hold()
    cluster.snapshots["ns-late/pvc-c"] = []
    before = cluster.changes.copy()
    assert cluster.run(**_ALL) == 3
    assert cluster.out[-1].startswith("REFUSE no snapshot as of its time for late/c, so nothing was changed")
    assert _changes(cluster) == [change for change in before if "jarvis-restore-" not in change]


def test_restore_all_after_a_stopped_namespace_still_names_every_claim_with_no_snapshot() -> None:
    """restore --all passes by a claim with no snapshot, as one that came since, for a stopped --namespace run of another app."""
    cluster = _drill()
    cluster.claim("keep", namespace="other", flux=None)
    cluster.snapshots["ns-other/pvc-keep"] = []
    cluster.stop_before = _write()
    assert cluster.run() == "stopped"
    cluster.stop_before = None
    assert cluster.run(**_ALL) == 3
    assert cluster.out[-1].startswith("REFUSE no snapshot as of its time for other/keep, so nothing was changed")


@pytest.mark.parametrize(("held", "ends"), [
    pytest.param(True, "jarvis restore --all, which lifts the hold", id="under-a-hold"),
    pytest.param(False, "jarvis restore --namespace demo", id="no-hold"),
])  # fmt: skip
def test_a_restore_given_up_takes_no_new_as_of(held: bool, ends: str) -> None:
    """--as-of on a restore given up and not yet ended restores nothing, and exits 0."""
    cluster = _drill()
    if held:
        _hold_drill(cluster)
    cluster.stop_before = _write()
    assert cluster.run() == "stopped"
    cluster.stop_before = None if held else _scale(2)
    assert cluster.run(give_up=True) == (0 if held else "stopped")
    cluster.stop_before = None
    assert cluster.run(as_of="2026-10-28T12:00:00Z") == 3
    assert cluster.out[-1] == f"REFUSE demo: its restore was given up: end it first, with {ends}"


def test_a_claim_removed_after_a_give_up_is_not_made_again() -> None:
    """restore --all, after a give-up under a hold, makes again a claim its owner has removed since."""
    cluster = _drill()
    _hold_drill(cluster)
    cluster.stop_before = _write()
    assert cluster.run() == "stopped"
    cluster.stop_before, cluster.given_up = None, True
    assert cluster.run(give_up=True) == 0
    cluster.delete(("pvc", "demo", "drill"))
    cluster.bad.clear()
    assert cluster.run(**_ALL, retire=["ns-demo/pvc-drill"]) == 0
    assert ("pvc", "demo", "drill") not in cluster.objects


def test_a_new_as_of_under_all_leaves_an_app_that_has_run_since() -> None:
    """restore --all --as-of, after a stop, rolls back an app that has run since its restore, or leaves it without a word; or --namespace can't."""
    cluster = _kept_hold()
    assert cluster.run(**_ALL, as_of="2026-10-28T12:00:00Z") == 0
    leaves = ("demo/drill: its app has run since its restore, so --all leaves it: jarvis restore --namespace demo --as-of 2026-10-28T12:00:00Z"
              " restores it anew")
    assert (cluster.out[0], cluster.left(), cluster.last) == (
        leaves, [], {("demo", "drill"): _AS_OF, ("late", "c"): "2026-10-28T12:00:00Z"})  # fmt: skip

    cluster = _kept_hold()
    assert cluster.run(as_of="2026-10-28T12:00:00Z") == 0
    assert cluster.last["demo", "drill"] == "2026-10-28T12:00:00Z"
    assert _record(cluster)["data"]["command"] == "--all"  # type: ignore[index]
    assert (cluster.run(**_ALL), [problem for problem in cluster.left() if "rolled back" not in problem]) == (0, [])


@pytest.mark.parametrize("flags", [pytest.param({"as_of": "2026-10-28T12:00:00Z"}, id="as-of"), pytest.param(_NODE, id="a-lost-node")])
def test_a_namespace_restored_anew_is_no_longer_alls_to_finish(flags: dict) -> None:
    """Restoring one finished namespace anew, and stopping, leaves a record that says --all, which would roll every other namespace back."""
    cluster = _drill()
    cluster.stop_before = _delete("configmap", "jarvis-restore-demo", "kube-system")
    assert cluster.run(**_ALL) == "stopped"
    if flags == _NODE:
        cluster.objects["pvc", "demo", "drill"]["spec"]["volumeName"], cluster.data["demo", "drill"] = "pv-old", "lost"
    cluster.stop_before = _write()
    assert cluster.run(**flags) == "stopped"
    assert _record(cluster)["data"]["command"] == "--namespace demo"  # type: ignore[index]


def _another_drill(cluster: _Model) -> None:
    """Claim demo/drill deleted, what Kyverno made for it gone too, and another made in its place."""
    cluster.delete(("pvc", "demo", "drill"))
    for key in list(cluster.stale):
        del cluster.stale[key], cluster.objects[key]
    cluster.claim("drill", flux=None)
    cluster.objects["pvc", "demo", "drill"]["metadata"]["creationTimestamp"] = _stamp(cluster.time + 1)


@pytest.mark.parametrize(("change", "left"), [
    pytest.param(lambda cluster: cluster.delete(("pvc", "demo", "drill")), "demo/drill is gone since its restore, so it is left out", id="gone"),
    pytest.param(_another_drill,
                 "demo/drill: its app has run since its restore, so this run leaves it as it is now", id="another-in-its-place"),
    pytest.param(lambda cluster: (cluster.objects["pvc", "demo", "drill"]["spec"].update(volumeName="pv-old"),
                                  cluster.data.update({("demo", "drill"): "lost"})),
                 "demo/drill: its app has run since its restore, so this run leaves it as it is now, with no node for its volume:"
                 " kubernetes.io/hostname In node-gone", id="its-node-gone"),
])  # fmt: skip
@pytest.mark.parametrize(("stop", "started"), [
    pytest.param(_delete("replicationdestination", "restore-drill"), False, id="destination-still-there"), pytest.param(_scale(2), False, id="app-stopped"),
    pytest.param(_delete("configmap", "jarvis-restore-demo", "kube-system"), True, id="app-started"),
])  # fmt: skip
def test_a_restored_claim_lost_before_the_app_started_is_restored_again(change: Callable[[_Model], object], left: str, stop: str, started: bool) -> None:
    """A stopped restore starts the app on a claim that's gone, empty or on a lost node, for its record says the claim is back; or restores one its app has run on again."""
    cluster = _drill()
    cluster.stop_before = stop
    assert cluster.run() == "stopped"
    cluster.stop_before = None
    change(cluster)
    cluster.bad.clear()
    cluster.written.clear()
    assert cluster.run(**({} if started else _NODE)) == 0
    if started:
        assert (_record(cluster), cluster.out[0], cluster.changes.count(_write())) == (None, left, 1)
    else:
        cluster.between(1)
        assert (cluster.left(), cluster.last["demo", "drill"], cluster.data["demo", "drill"]) == ([], _AS_OF, "used")


@pytest.mark.parametrize("writing", [False, True])
def test_backup_none_set_after_the_stop_leaves_the_claim(writing: bool) -> None:
    """A re-run waits for a source that backup: none has done away with, so the app stays down; or it starts the app on what a killed mover half wrote."""
    cluster = _drill()
    cluster.want.clear()
    cluster.stop_before = None if writing else _write()
    cluster.stop_when = ("replicationdestination", "demo", "restore-drill")
    assert cluster.run() == "stopped"
    cluster.stop_before, cluster.stop_when, cluster.never_done, cluster.given_up = None, None, True, True
    cluster.objects["pvc", "demo", "drill"]["metadata"]["annotations"] = {"backup": "none"}
    del cluster.objects["replicationsource", "demo", "drill"]
    changes = len(cluster.changes)
    assert cluster.run() == (3 if writing else 0)
    if writing:
        assert (cluster.out, len(cluster.changes)) == ([_NONE_RESTORED, "REFUSE demo/drill is half restored by a stopped run, and backup: none now: take that"
                                                        " off to finish its restore, or end it as it is with --namespace demo --give-up"], changes)  # fmt: skip
        assert cluster.run(give_up=True) == 0
        assert "LEFT demo/drill: half restored" in cluster.out
    else:
        assert cluster.out[1:] == ["PASS demo/drill: backup: none, nothing to restore", _NONE_RESTORED]
    assert cluster.left() == []


@pytest.mark.parametrize("scope", [pytest.param({}, id="namespace"), pytest.param(_ALL, id="all")])
@pytest.mark.parametrize("noted", [pytest.param(False, id="its-mover-there"), pytest.param(True, id="its-mover-cleared")])
def test_a_half_restored_claim_with_no_snapshot_is_never_taken_as_it_is(scope: dict, noted: bool) -> None:
    """A new --as-of with no snapshot calls a volume a killed mover half wrote untouched, and offers to start the app on it, or --accept-empty does."""
    cluster = _drill()
    cluster.stop_when = ("replicationdestination", "demo", "restore-drill")
    assert cluster.run(**scope, as_of="2026-10-29T03:00:00Z") == "stopped"
    cluster.stop_when = None
    if noted:  # a second run, stopped as it had cleared the first one's mover
        cluster.stop_before = _write()
        assert cluster.run(**scope, as_of="2026-10-29T02:00:00Z") == "stopped"
        cluster.stop_before = None
    before = cluster.changes.copy()
    for accepted in ({}, {"accept_empty": ["demo/drill"]}):
        assert cluster.run(**scope, as_of="2026-10-20T00:00:00Z", **accepted) == 3
        assert (cluster.out[-1], _changes(cluster)) == ((
            "REFUSE no snapshot as of its time for demo/drill, so nothing was changed: run it again with --as-of <time>; a stopped run wrote to"
            " demo/drill: jarvis restore --namespace <its namespace> --give-up ends its restore as it is" if scope else
            "REFUSE demo/drill is half restored by a stopped run, and has no snapshot as of 2026-10-20T00:00:00Z (its newest is of 2026-10-28T01:00:00Z):"
            " run it again with --namespace demo --as-of <time>, or with --namespace demo --give-up to end its restore as it is."),
            [change for change in before if "jarvis-restore-" not in change])  # fmt: skip
    cluster.bad.clear()
    cluster.as_of = "2026-10-29T01:00:00Z"
    assert (cluster.run(**scope, as_of=cluster.as_of), cluster.left()) == (0, [])


def test_a_half_restored_claim_whose_mover_finds_no_snapshot_is_not_accepted() -> None:
    """--accept-empty starts the app on a half-written volume once its next mover finds the snapshot forgotten."""
    cluster = _drill()
    cluster.stop_when = ("replicationdestination", "demo", "restore-drill")
    assert cluster.run(as_of="2026-10-29T03:00:00Z") == "stopped"
    cluster.stop_when, cluster.stop_before = None, _write()
    assert cluster.run(as_of="2026-10-29T02:00:00Z") == "stopped"
    cluster.stop_before, cluster.mover_log = None, _NO_SNAPSHOT_LOG
    assert cluster.run(accept_empty=["demo/drill"]) == 1
    assert cluster.out[-1].startswith("FAIL demo/drill is half restored by a stopped run, and has no snapshot as of 2026-10-29T02:00:00Z: run it again")
    assert cluster.objects["deployment", "demo", "writer"]["spec"]["replicas"] == 0


def test_an_accepted_claims_mover_that_was_running_is_no_half_restore() -> None:
    """A re-run takes the mover it goes on with, which finds no snapshot, for one that wrote, and refuses what --accept-empty let past."""
    cluster = _drill()
    cluster.snapshots, cluster.mover_log, cluster.given_up = {"ns-demo/pvc-drill": []}, _NO_SNAPSHOT_LOG, True
    cluster.stop_when = ("replicationdestination", "demo", "restore-drill")
    assert cluster.run(accept_empty=["demo/drill"]) == "stopped"
    cluster.stop_when = None
    assert (cluster.run(), cluster.out[-2]) == (0, "ACCEPT empty demo/drill")


@pytest.mark.parametrize(("flags", "again", "left"), [
    pytest.param(_NODE, {}, True, id="namespace"), pytest.param({**_ALL, **_NODE}, _ALL, True, id="all"),
    pytest.param({**_NODE, "as_of": "2026-10-28T12:00:00Z"}, {}, True, id="as-of"),
    pytest.param({**_ALL, **_NODE}, {**_ALL, "as_of": "2026-10-28T12:00:00Z"}, True, id="all-as-of"),
    pytest.param({**_NODE, "as_of": "2026-10-28T12:00:00Z"}, {**_NODE, "as_of": "2026-10-28T12:00:00Z"}, True, id="the-same-flags"),
    pytest.param(_NODE, {"as_of": "2026-10-28T12:00:00Z"}, False, id="asked-for-by-time"),
])  # fmt: skip
def test_a_node_that_comes_back_keeps_its_volume(flags: dict, again: dict, left: bool) -> None:
    """A re-run restores the last backup over a volume whose node has come back with every write since."""
    cluster = _drill("lost")
    cluster.stop_before = _pause()
    assert cluster.run(**flags) == "stopped"
    cluster.stop_before = None
    cluster.node_returns()
    if not left:
        cluster.healthy.clear()
        cluster.stop_before = _write()
        assert cluster.run(**again) == "stopped"
        cluster.stop_before = None
    assert cluster.run(**({} if not left else again)) == 0
    cluster.between(1)
    assert ("demo/drill: its node is back, so it is left as it is" in cluster.out, cluster.data["demo", "drill"], cluster.left()) == (
        left, "live" if left else "used", [])  # fmt: skip


_AT = "2026-10-28T12:00:00Z"


@pytest.mark.parametrize(("again", "restored"), [
    pytest.param({}, False, id="bare"), pytest.param({**_NODE, "as_of": _AT}, False, id="the-same-command"),
    pytest.param({**_ALL, **_NODE, "as_of": _AT}, False, id="all"), pytest.param({**_ALL, "as_of": _AT}, False, id="all-as-of"),
    pytest.param({"as_of": _AT}, True, id="asked-for-by-time"),
])  # fmt: skip
@pytest.mark.parametrize("first", [pytest.param(_NODE, id="as-of-later"), pytest.param({**_NODE, "as_of": _AT}, id="as-of-first")])
def test_a_volume_kept_once_is_kept_by_every_later_run(first: dict, again: dict, restored: bool) -> None:
    """A run after the one that kept a volume, for its node was back, writes the backup over it; or skips it where it is asked for by time."""
    cluster = _drill("lost")
    cluster.stop_before = _pause()
    assert cluster.run(**first) == "stopped"
    cluster.node_returns()
    cluster.stop_before = _scale(2)
    assert cluster.run(**_NODE, as_of=_AT) == "stopped"
    assert (cluster.out[0], cluster.data["demo", "drill"]) == ("demo/drill: its node is back, so it is left as it is", "live")
    cluster.stop_before = None
    if restored:  # and killed as its mover writes, it is finished, not kept half written
        cluster.stop_when = ("replicationdestination", "demo", "restore-drill")
        assert cluster.run(**again) == "stopped"
        cluster.stop_when = None
        cluster.healthy.clear()
        again = {}
    assert cluster.run(**again) == 0
    cluster.between(1)
    assert (cluster.data["demo", "drill"], cluster.last.get(("demo", "drill"))) == (("used", _AT) if restored else ("live", None))
    assert cluster.left() == []


def test_a_new_mover_waits_for_a_killed_one_whose_job_is_still_listed() -> None:
    """A run killed just after it deleted a destination leaves a mover writing, and the next starts another beside it."""
    cluster = _drill()
    cluster.stop_when = ("replicationdestination", "demo", "restore-drill")
    assert cluster.run(as_of="2026-10-29T03:00:00Z") == "stopped"
    cluster.stop_when = None

    def killed(cluster: _Model) -> None:
        cluster.dead = True
        raise _Killed

    cluster.on_change = {_delete("replicationdestination", "restore-drill"): killed}
    assert cluster.run(as_of=_AT) == "stopped"
    cluster.as_of = _AT
    cluster.bad.clear()
    assert (cluster.run(), cluster.left()) == (0, [])


def test_a_restored_volume_whose_node_went_and_came_back_is_not_restored_again() -> None:
    """A node that goes once a claim is back, and returns before the app started, has that claim restored a second time."""
    cluster = _drill()
    cluster.stop_before = _scale(2)
    assert cluster.run() == "stopped"
    cluster.objects["pvc", "demo", "drill"]["spec"]["volumeName"], cluster.data["demo", "drill"] = "pv-old", "lost"
    cluster.stop_before = _pause()
    assert cluster.run(**_NODE) == "stopped"
    cluster.stop_before = None
    cluster.node_returns()
    assert cluster.run() == 0
    assert (cluster.out[0], cluster.changes.count(_write())) == ("demo/drill: its node is back, so it is left as it is", 1)


def test_a_node_that_comes_back_as_restore_runs_keeps_its_volume() -> None:
    """restore deletes a claim whose node came back while it waited for the app to stop."""
    cluster = _drill("lost")
    cluster.on_change = {_pause(): _Model.node_returns}
    assert cluster.run(**_NODE) == 1
    assert (cluster.out[-2], _delete_claim() in cluster.changes) == ("FAIL demo/drill: its node is back, so its volume isn't deleted", False)
    assert (cluster.run(), cluster.data["demo", "drill"]) == (0, "live")


def test_a_bare_re_run_keeps_what_the_flags_accepted() -> None:
    """The same command without its flags refuses, or stops at, what --accept-empty or --retire let the stopped run past."""
    cluster = _drill()
    cluster.snapshots, cluster.mover_log, cluster.given_up = {"ns-demo/pvc-drill": []}, _NO_SNAPSHOT_LOG, True
    cluster.hold("ns-demo/pvc-drill", "ns-ghost/pvc-gone")
    cluster.stop_before = _write()
    assert cluster.run(**_ALL, accept_empty=["demo/drill"], retire=["ns-ghost/pvc-gone"]) == "stopped"
    cluster.stop_before = None
    assert cluster.run(**_ALL) == 0
    assert cluster.out[-4:] == ["ACCEPT empty demo/drill", "HOLD retired ns-ghost/pvc-gone", "HOLD lifted", "SUMMARY restored=0 accepted=1 retired=1"]
    assert cluster.left() == []


def test_a_lost_claim_that_joins_a_stopped_restore_is_as_of_that_run() -> None:
    """A claim lost after the stop is restored as of the record, older than its last backups, or as of its own creation, older than any."""
    cluster = _drill()
    cluster.stop_before = _write()
    assert cluster.run(**_ALL) == "stopped"
    cluster.stop_before = None
    cluster.claim("late", "lost", flux=None)
    cluster.bad.clear()
    cluster.time = 3600
    assert cluster.run(**_ALL, **_NODE) == 0
    assert (cluster.last["demo", "late"][:15], cluster.left()) == (_stamp(3600)[:15], [])


def test_what_an_operator_had_suspended_stays_so() -> None:
    """restore resumes a CronJob, Kustomization or workload it hadn't stopped."""
    cluster = _drill(flux="kustomization")
    cluster.app("cronjob", "tidy", "drill")
    cluster.app("deployment", "off", "drill", replicas=0)
    for key in (("cronjob", "demo", "tidy"), ("kustomization", "flux-system", "demo")):
        cluster.objects[key]["spec"]["suspend"] = True
    assert cluster.run() == 0
    assert [change for change in _changes(cluster) if change.startswith(("patch", "scale"))] == [_scale(0), _scale(2)]


def test_the_kustomization_that_applies_only_the_claim_is_suspended() -> None:
    """The Kustomization that applies the claim, and not the workload, undoes its pause within 10 minutes."""
    cluster = _drill(app=False, flux="kustomization")
    cluster.app("deployment", "writer", "drill", flux=None)
    assert cluster.run() == 0
    assert (_changes(cluster)[0], _changes(cluster)[-1]) == (_suspend(True), _suspend(False))


def test_the_app_does_not_start_beside_a_mover_job() -> None:
    """restore starts the app while a deleted destination's Job is still there, whose next pod writes on."""
    cluster = _drill()
    cluster.add("job", "demo", "volsync-dst-old", metadata={"ownerReferences": [{"kind": "ReplicationDestination", "name": "restore-drill", "controller": True}]},
                spec={"template": {"spec": {}}})  # fmt: skip
    assert cluster.run() == 1
    assert (cluster.out[-2:], _changes(cluster)[-1]) == (
        ["FAIL demo/drill: its restore's mover Job is still there", _STOPPED], _delete("replicationdestination", "restore-drill"))


def test_a_destination_deleted_under_its_restore_ends_it_at_once() -> None:
    """restore waits its whole 30 minutes for a destination that something deleted."""
    cluster = _drill()

    def deleted(cluster: _Model) -> None:
        cluster.on_tick = None
        cluster.delete(("replicationdestination", "demo", "restore-drill"))

    cluster.on_tick = lambda cluster: deleted(cluster) if cluster.movers else None
    assert cluster.run() == 1
    assert cluster.out[-2:] == ["FAIL demo/drill: something deleted its ReplicationDestination as its mover ran", _STOPPED]


def test_a_mover_that_ends_as_the_re_run_waits_is_not_run_again() -> None:
    """A re-run gives a new id to a destination whose mover has just finished, and VolSync restores the claim a second time."""
    cluster = _drill()
    cluster.stop_when = ("replicationdestination", "demo", "restore-drill")
    assert cluster.run() == "stopped"
    cluster.stop_when = None
    cluster.leaving["demo", "drill"] = 6  # a pod that holds the claim for longer than the mover runs
    cluster.bad.clear()
    assert cluster.run() == 0
    assert (cluster.left(), [change for change in cluster.changes if "patch" in change]) == ([], [])


def test_a_log_counts_only_for_the_mover_that_wrote_it() -> None:
    """A re-run takes the finished mover's log for the one that runs, and starts the app on a half-written volume."""
    cluster = _drill()
    cluster.stop_when = ("replicationdestination", "demo", "restore-drill")
    assert cluster.run() == "stopped"
    cluster.stop_when = None
    cluster.between(4)
    # A run gives the finished destination a new id, VolSync starts another mover, and the run is killed.
    destination = cluster.objects["replicationdestination", "demo", "restore-drill"]
    assert destination["status"]["latestMoverStatus"]["logs"] == _RESTORED_LOG
    destination["spec"]["trigger"]["manual"] = "restore-killed"
    cluster.volsync("demo", "restore-drill")
    cluster.bad.clear()
    assert (cluster.run(), cluster.left()) == (0, [])


def test_restore_waits_for_kyverno_to_enroll_a_new_claim() -> None:
    """restore refuses a claim made a moment ago, which Kyverno is about to give its Secret and source: the drill's own is."""
    cluster = _drill()
    for key in (("secret", "demo", "restic-drill"), ("replicationsource", "demo", "drill")):
        del cluster.objects[key]
    cluster.on_tick = lambda cluster: cluster.kyverno("demo", "drill")
    assert cluster.run() == 0
    assert _lines("demo/drill")[0] == cluster.out[0]


def test_snapshots_are_listed_in_a_pod_shaped_as_restic_checks(tmp_path: Path) -> None:
    """The snapshots pod takes other than restic-check's node, mounts and passwords, or lists a repository with the wrong one, or one with no backup yet as an error."""
    cluster = _drill()
    template = cluster.objects["cronjob", "platform-backups", "restic-check"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    template |= {"affinity": {"nodeAffinity": {"kept": True}}, "volumes": [{"name": "repositories"}]}
    pods: list[dict] = []
    cluster.on_change = {"create Pod platform-backups/jarvis-restore-snapshots": lambda cluster: pods.append(cluster.wrote)}
    assert cluster.run() == 0
    [container] = pods[0]["spec"].pop("containers")
    assert pods[0]["spec"] == {"affinity": template["affinity"], "volumes": template["volumes"], "restartPolicy": "Never", "activeDeadlineSeconds": 600}
    assert {**container, "command": container["command"][3:]} == {**template["containers"][0], "command": ["snapshots", "ns-demo/pvc-drill"]}

    restic, repositories, own = require_cli("restic"), tmp_path / "repositories", tmp_path / "credentials" / "app-notes"
    own.mkdir(parents=True)
    (own / "RESTIC_PASSWORD").write_text("notes", encoding="utf-8")
    env = {"PATH": f"{Path(restic).parent}:/usr/bin:/bin", "RESTIC_PASSWORD": "core", "RESTIC_CACHE_DIR": str(tmp_path / "cache"),
           "OWN_PASSWORD_REPOSITORIES": "ns-app-*/*"}  # fmt: skip
    for repository, password in (("ns-demo/pvc-drill", "core"), ("ns-app-notes/pvc-data", "notes")):
        subprocess.run([restic, "--repo", str(repositories / repository), "init"], check=True, capture_output=True, env={**env, "RESTIC_PASSWORD": password})
    subprocess.run([restic, "--repo", str(repositories / "ns-demo/pvc-drill"), "backup", "--quiet", str(own)], check=True, env=env)
    script = container["command"][2].replace("/repositories", str(repositories)).replace("/credentials", str(tmp_path / "credentials"))
    listed = subprocess.run(["/bin/sh", "-c", script, "snapshots", "ns-demo/pvc-drill", "ns-app-notes/pvc-data", "ns-demo/pvc-new"],
                            check=True, capture_output=True, text=True, env=env).stdout  # fmt: skip
    found = {line.partition(" ")[0]: json.loads(line.partition(" ")[2]) for line in listed.splitlines()}
    assert {name: [each["paths"] for each in taken] for name, taken in found.items()} == {
        "ns-demo/pvc-drill": [[str(own)]], "ns-app-notes/pvc-data": [], "ns-demo/pvc-new": []}  # fmt: skip
    shut = subprocess.run(["/bin/sh", "-c", script, "snapshots", "ns-demo/pvc-drill"], capture_output=True, text=True, env={**env, "RESTIC_PASSWORD": "other"})
    assert (shut.returncode, shut.stdout, "wrong password" in shut.stderr) == (1, "FAIL ns-demo/pvc-drill\n", True)


@pytest.mark.parametrize(("taken", "found"), [
    pytest.param("2026-10-29T00:00:09.9Z", True, id="in-the-second"), pytest.param("2026-10-29T00:00:10Z", False, id="a-second-late"),
])
def test_a_snapshot_counts_as_volsyncs_mover_picks_it(taken: str, found: bool) -> None:
    """restore refuses for a snapshot the mover would take, or stops the app for one it wouldn't: to the second, up to the as-of itself."""
    cluster = _drill()
    cluster.snapshots["ns-demo/pvc-drill"] = [taken]
    assert (cluster.run() == 0) == found


@pytest.mark.parametrize(("status", "log", "message"), [
    pytest.param("Failed", "Fatal: no such image\n", "list snapshots: Fatal: no such image", id="failed"),
    # Either stream can come first.
    pytest.param("Failed", "ns-a/pvc-b []\nFatal: wrong password\nFAIL ns-demo/pvc-drill\n",
                 "list snapshots: ns-demo/pvc-drill does not open: Fatal: wrong password", id="one-does-not-open"),
    pytest.param("Failed", "FAIL ns-demo/pvc-drill\nFatal: wrong password\n",
                 "list snapshots: ns-demo/pvc-drill does not open: Fatal: wrong password", id="one-does-not-open-said-first"),
    pytest.param("Succeeded", "", "list snapshots: no answer for ns-demo/pvc-drill", id="says-nothing"),
])
def test_a_snapshots_pod_that_does_not_answer_is_no_empty_repository(status: str, log: str, message: str) -> None:
    """A failed or cut-off listing reads as a claim with no snapshot, which invites --accept-empty."""
    cluster = _drill()
    cluster.on_change = {"create Pod platform-backups/jarvis-restore-snapshots": lambda cluster: cluster.objects[
        "pod", "platform-backups", "jarvis-restore-snapshots"].update(status={"phase": status}, log=log)}  # fmt: skip
    assert cluster.run() == 1
    assert (cluster.out, _changes(cluster)) == ([_NONE_RESTORED, f"FAIL {message}"], [])


# The stop model: a restore stopped at every kubectl call, then the same command again.


def _two(cluster: _Model, *, namespace: str = "demo", flux: str = "kustomization", want: bool = True) -> _Model:
    for name in ("a-one", "b-two"):
        cluster.claim(name, namespace=namespace, flux=flux, want=want)
    cluster.app("deployment", "writer", "a-one", "b-two", namespace=namespace, flux=flux)
    return cluster


def _held(cluster: _Model, *more: str) -> _Model:
    cluster.hold(*(f"ns-{namespace}/pvc-{name}" for namespace, name in sorted(cluster.want)), *more)
    return cluster


def _needing_a_node(cluster: _Model, *more: str) -> _Model:
    cluster.claim("a-kept", want=False)
    cluster.claim("drill", "lost")
    for name in more:
        cluster.claim(name, "none")
    cluster.app("deployment", "writer", "a-kept", "drill", *more)
    return cluster


def _two_lost(cluster: _Model) -> _Model:
    """One app's claim on a lost node, and another's in a namespace the first run may not reach."""
    for namespace in ("demo", "other"):
        cluster.claim("drill", "lost", namespace=namespace)
        cluster.app("deployment", "writer", "drill", namespace=namespace)
    return cluster


def _two_unbound(cluster: _Model) -> _Model:
    cluster.claim("a-new", "none")
    cluster.claim("b-new", "none")
    cluster.app("deployment", "writer", "a-new", "b-new")
    cluster.pending.add("writer")
    cluster.objects["kustomization", "flux-system", "demo"]["status"] = {}  # it has listed nothing yet
    return cluster


def _three_kinds(cluster: _Model) -> _Model:
    for name in ("a-one", "b-two", "c-three"):
        cluster.claim(name)
    cluster.app("deployment", "writer", "a-one")
    cluster.app("statefulset", "store", "b-two")
    cluster.app("cronjob", "tidy", "c-three")
    return cluster


def _forged(cluster: _Model) -> _Model:
    cluster.claim("a-one", flux="helmrelease")
    cluster.app("deployment", "writer", "a-one", flux="helmrelease", forged=True)
    return cluster


def _late(cluster: _Model, *, held: bool) -> _Model:
    """Between the first command and the next, another app comes, with no backup yet, and under a hold a claim that waits for Flux to make it."""
    def arrives(cluster: _Model) -> None:
        cluster.claim("d-new", "none", namespace="new", want=False)
        cluster.app("deployment", "reader", "d-new", namespace="new")
        if cluster.recorded:  # a restore that changed nothing yet refuses instead
            cluster.snapshots["ns-new/pvc-d-new"] = []
        if held:
            cluster.want.add(("demo", "c-late"))
            cluster.owner("kustomization", "demo")["claims"].append("c-late")
            cluster.data["demo", "c-late"] = "none"
            cluster.app("deployment", "reader", "c-late", flux=None)

    cluster.arrivals.append(arrives)
    return _held(cluster, "ns-demo/pvc-c-late") if held else cluster


def _returning(cluster: _Model) -> _Model:
    """Between the first command and the next, the lost node comes back."""
    cluster.arrivals.append(lambda cluster: cluster.node_returns() if cluster.noted() else None)
    return cluster


def _beside_a_kept_one(cluster: _Model) -> _Model:
    """One app's two claims, of which --accept-empty is to leave b-kept as it is."""
    cluster.claim("a-one")
    cluster.claim("b-kept", want=False)
    cluster.app("deployment", "writer", "a-one", "b-kept")
    return cluster


def _stopped_in(cluster: _Model, claim: str, **flags: object) -> _Model:
    """A restore killed once this claim's mover runs, and given up from here on."""
    cluster.stop_when = ("replicationdestination", "demo", f"restore-{claim}")
    assert cluster.run(**flags) == "stopped"
    cluster.between(1)
    cluster.stop_when, cluster.given_up = None, True
    return cluster


def _another_as_of(cluster: _Model) -> _Model:
    """A restore killed in its second claim, and run again as of another time."""
    cluster.as_of = _AS_OF
    cluster.stop_when = ("replicationdestination", "demo", "restore-b-two")
    assert cluster.run(as_of=_AS_OF) == "stopped"
    cluster.between(1)
    cluster.stop_when, cluster.as_of = None, "2026-10-28T12:00:00Z"
    return cluster


def _left_before(cluster: _Model) -> _Model:
    """A finished destination of an older restore, for the as-of this one takes."""
    status = {"as_of": _AS_OF, "lastManualSync": "old", "latestMoverStatus": {"result": "Successful", "logs": _RESTORED_LOG}}
    cluster.time = -60
    cluster.add("replicationdestination", "demo", "restore-a-one", status=status, spec={
        "trigger": {"manual": "old"}, "restic": {"destinationPVC": "a-one", "restoreAsOf": _AS_OF}})  # fmt: skip
    cluster.time = 0
    return cluster


_GIVE_UP = {"give_up": True}
_CASES = [
    pytest.param(lambda cluster: _needing_a_node(cluster, "z-new"), [_NODE], id="a-lost-an-unbound-and-a-healthy-claim"),
    pytest.param(lambda cluster: _returning(_needing_a_node(cluster)), [_NODE], id="the-lost-node-returns"),
    pytest.param(lambda cluster: _returning(_two_lost(cluster)), [{**_ALL, **_NODE}], id="the-lost-node-returns-under-all"),
    pytest.param(_two_unbound, [_NODE], id="two-unbound-claims"),
    pytest.param(_two, [{}], id="two-claims"),
    pytest.param(_two, [_ALL], id="all"),
    pytest.param(lambda cluster: _held(_two(cluster)), [_ALL], id="all-under-a-hold"),
    pytest.param(lambda cluster: _two(_two(cluster), namespace="other"), [_ALL], id="all-over-two-namespaces"),
    pytest.param(lambda cluster: _held(_two(_two(cluster), namespace="other")), [_ALL], id="all-over-two-namespaces-under-a-hold"),
    pytest.param(lambda cluster: _held(_two(_two(cluster), namespace="other")), [{}, _ALL], id="namespace-then-all-under-a-hold"),
    pytest.param(lambda cluster: _late(_two(cluster), held=False), [_ALL], id="a-claim-that-appears-between-runs"),
    pytest.param(lambda cluster: _late(_two(cluster), held=True), [_ALL], id="a-held-claim-made-after-the-first-run"),
    pytest.param(_three_kinds, [{}], id="a-deployment-a-statefulset-and-a-cronjob"),
    pytest.param(lambda cluster: _two(cluster, flux="helmrelease"), [{}], id="a-chart-app"),
    pytest.param(_forged, [{}], id="a-forged-label"),
    pytest.param(lambda cluster: _another_as_of(_two(cluster)), [{"as_of": "2026-10-28T12:00:00Z"}], id="another-as-of-on-the-re-run"),
    pytest.param(_beside_a_kept_one, [{"as_of": "2026-10-28T12:00:00Z", "accept_empty": ["demo/b-kept"]}], id="as-of-beside-an-accepted-claim"),
    pytest.param(lambda cluster: _left_before(_two(cluster)), [{}], id="a-destination-from-before"),
    pytest.param(lambda cluster: _lifting(_held(_two(_two(cluster), namespace="other"))), [_ALL], id="the-holds-lift"),
    pytest.param(lambda cluster: _stopped_in(_two(cluster), "b-two"), [_GIVE_UP], id="give-up"),
    # b-two was never paused by itself, only by the hold.
    pytest.param(lambda cluster: _stopped_in(_held(_two(cluster)), "a-one"), [_GIVE_UP, _ALL], id="give-up-under-a-hold"),
]


def _lifting(cluster: _Model) -> _Model:
    """Every claim restored a namespace at a time, so all that restore --all has left is the lift."""
    for namespace in ("demo", "other"):
        assert cluster.run(in_namespace=namespace) == 0
        cluster.between(1)
    return cluster


def _follow(cluster: _Model, commands: list[dict], runs: int, polls: int = 2) -> int:
    """Run each command, again until it exits 0, in at most this many runs; how many it took."""
    taken = 0
    for flags in commands:
        cluster.took = False
        while True:
            taken, before = taken + 1, cluster.calls
            ended = cluster.run(**flags)
            if cluster.took and cluster.noted():  # a re-run needs no flags but which restore it is
                flags = {key: value for key, value in flags.items() if key in ("in_namespace", "all_pvcs", "give_up")}
            cluster.left_writing |= bool(cluster.movers)
            cluster.between(polls if taken == 1 else 2)
            # verify names a restore to run again; the one stopped after its record was gone has ended.
            hit = cluster.stop is not None and before < cluster.stop[0] <= cluster.calls
            if ended == 0 or hit and cluster.recorded and not any(kind == "configmap" and where == "kube-system" for kind, where, _ in cluster.objects):
                break
            if taken == runs:
                cluster.bad.append(f"the last run ended with {ended}")
                return taken
    return taken


def _made_by(make: Callable[[_Model], _Model], stop: tuple[int, bool, str] | None = None) -> _Model:
    cluster = make(_Model())
    cluster.calls, cluster.stop = 0, stop
    cluster.log.clear()
    return cluster


def _stops(make: Callable[[_Model], _Model], commands: list[dict]) -> tuple[int, dict[str, list[str]]]:
    """These commands stopped at every place (an error, Ctrl-C or a kill, before and after each change), and what each that ends wrong leaves."""
    whole = _made_by(make)
    runs = _follow(whole, commands, 3)
    total, wrong = 1, defaultdict(list, {problem: ["with no stop"] for problem in whole.left()})
    for number, verb in enumerate(whole.log, start=1):
        for after, how in [(False, "error")] if verb in ("get", "logs") else itertools.product((False, True), ("error", "ctrl-c", "kill")):
            for polls in (1, 6):  # the next run finds the stopped one's mover still writing, or done
                total += 1
                cluster = _made_by(make, (number, after, how))
                _follow(cluster, commands, runs + 1, polls)
                for problem in cluster.left():
                    wrong[problem].append(f"{how} {'after' if after else 'before'} call {number} ({verb}), then {polls} polls")
                if not cluster.left_writing:
                    break
    return total, wrong


@pytest.mark.restore_stops
@pytest.mark.parametrize(("make", "commands"), _CASES)
def test_the_same_command_finishes_a_restore_stopped_anywhere(make: Callable[[_Model], _Model], commands: list[dict]) -> None:
    """A stop leaves an app on half its data or beside a mover, a finished claim restored again, backups of data not back, or a state the same command doesn't finish."""
    total, wrong = _stops(make, commands)
    assert {problem: (len(places), places[:3]) for problem, places in wrong.items()} == {}, f"of {total} stops"
