"""ci/e2e/stalled: e2e's wait ends, and says why, when Flux reports a stalled resource."""

from __future__ import annotations

import json
import stat

import pytest

from support import load_script

stalled = load_script("ci", "e2e", "stalled")


def _flux(kind: str, name: str, **conditions: tuple[str, str, str]) -> dict:
    """A Flux object whose conditions are type=(status, reason, message)."""
    return {
        "kind": kind,
        "metadata": {"namespace": "flux-system", "name": name},
        "status": {"conditions": [{"type": t, "status": s, "reason": r, "message": m} for t, (s, r, m) in conditions.items()]},
    }


def _pod(name: str, *, phase: str = "Pending", ready: bool = False, init: list | None = None, containers: list | None = None, conditions: list | None = None) -> dict:
    status = {
        "phase": phase,
        "conditions": conditions if conditions is not None else [{"type": "Ready", "status": "True" if ready else "False"}],
        "initContainerStatuses": init or [],
        "containerStatuses": containers or [],
    }
    return {"metadata": {"namespace": "platform-x", "name": name}, "status": status}


def _waiting(name: str, reason: str, message: str = "") -> dict:
    return {"name": name, "state": {"waiting": {"reason": reason, "message": message}}}


FAILED_EARLY = "health check failed after 5m: failed early due to stalled resources: [Deployment/platform-x/web status: 'Failed']"


@pytest.mark.parametrize(
    ("object", "expected"),
    [
        pytest.param(
            _flux("HelmRelease", "app", Ready=("False", "InstallFailed", "install retries exhausted"), Stalled=("True", "RetriesExceeded", "stalled")),
            ["HelmRelease/flux-system/app: install retries exhausted"],
            id="a-stalled-condition",
        ),
        pytest.param(
            _flux("Kustomization", "platform-configs", Ready=("False", "HealthCheckFailed", FAILED_EARLY)),
            [f"Kustomization/flux-system/platform-configs: {FAILED_EARLY}"],
            id="flux-failed-a-resource-early",
        ),
        pytest.param(_flux("Kustomization", "features", Ready=("False", "DependencyNotReady", "dependency 'flux-system/platform-configs' is not ready")), [], id="waiting-on-a-dependency"),
        pytest.param(_flux("GitRepository", "core", Ready=("True", "Succeeded", "stored artifact")), [], id="ready"),
        pytest.param(_flux("Kustomization", "features", Ready=("False", "Progressing", "Reconciliation in progress"), Stalled=("False", "Progressing", "")), [], id="a-stalled-condition-that-is-false"),
        pytest.param({"kind": "Kustomization", "metadata": {"namespace": "flux-system", "name": "new"}}, [], id="no-status-yet"),
    ],
)
def test_a_flux_object_is_stalled_when_flux_says_so(object: dict, expected: list[str]) -> None:
    """Stalled=True, or Flux's own early failure of a resource, names the object and Flux's message; progress does not."""
    assert stalled.stalled([object]) == expected


def test_each_not_ready_pod_says_why_it_is_waiting() -> None:
    """A pod's waiting reason and message, init containers too; a pod that waits for nothing gives its condition; a ready or finished pod is left out."""
    pods = [
        _pod("pull", containers=[_waiting("web", "ImagePullBackOff", 'Back-off pulling image "x/y:1": 429 Too\nMany Requests')]),
        _pod("init", init=[_waiting("wait", "PodInitializing")], containers=[_waiting("web", "PodInitializing")]),
        _pod("unplaced", conditions=[{"type": "PodScheduled", "status": "False", "reason": "Unschedulable", "message": "0/3 nodes are available"}]),
        _pod("running", phase="Running", ready=True),
        _pod("done", phase="Succeeded"),
    ]
    assert stalled.why(pods) == [
        'platform-x/pull: web waiting ImagePullBackOff: Back-off pulling image "x/y:1": 429 Too Many Requests',
        "platform-x/init: wait waiting PodInitializing",
        "platform-x/init: web waiting PodInitializing",
        "platform-x/unplaced: not PodScheduled, Unschedulable: 0/3 nodes are available",
    ]


def _kubectl(tmp_path, monkeypatch, flux: list[dict], pods: list[dict]) -> None:
    """A kubectl on PATH that lists Flux's objects and the pods from these."""
    (tmp_path / "flux.json").write_text(json.dumps({"items": flux}), encoding="utf-8")
    (tmp_path / "pods.json").write_text(json.dumps({"items": pods}), encoding="utf-8")
    script = tmp_path / "bin" / "kubectl"
    script.parent.mkdir()
    script.write_text(f'#!/bin/sh\ncase "$2" in pods) cat {tmp_path}/pods.json;; *) cat {tmp_path}/flux.json;; esac\n', encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{script.parent}:/usr/bin:/bin")


def test_a_stalled_resource_fails_the_wait_and_prints_why(tmp_path, monkeypatch, capsys) -> None:
    """The exit status the wait reads is 1, with the stalled object and each not-ready pod's reason."""
    _kubectl(
        tmp_path, monkeypatch,
        [_flux("Kustomization", "platform-configs", Ready=("False", "HealthCheckFailed", FAILED_EARLY))],
        [_pod("web-1", containers=[_waiting("web", "ErrImagePull", "429 Too Many Requests")]), _pod("ok", phase="Running", ready=True)],
    )
    assert stalled.main() == 1
    assert capsys.readouterr().out == (
        "Flux reports a stalled resource:\n"
        f"  Kustomization/flux-system/platform-configs: {FAILED_EARLY}\n"
        "Pods not ready:\n"
        "  platform-x/web-1: web waiting ErrImagePull: 429 Too Many Requests\n"
    )


def test_a_cluster_still_coming_up_is_silent_and_passes(tmp_path, monkeypatch, capsys) -> None:
    """Progress is for kubectl wait to judge: nothing is printed and the wait goes on."""
    _kubectl(tmp_path, monkeypatch, [_flux("Kustomization", "features", Ready=("False", "Progressing", "in progress"))], [_pod("web-1", containers=[_waiting("web", "ContainerCreating")])])
    assert stalled.main() == 0
    assert capsys.readouterr().out == ""


def test_kubectl_with_no_answer_is_silent_and_passes(tmp_path, monkeypatch, capsys) -> None:
    """An API server that does not answer is for kubectl wait to report: nothing is printed and the wait goes on."""
    (tmp_path / "kubectl").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (tmp_path / "kubectl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert stalled.main() == 0
    assert capsys.readouterr().out == ""


def test_a_stall_with_every_pod_ready_prints_only_the_resource(tmp_path, monkeypatch, capsys) -> None:
    """A stalled resource that no pod explains (a chart that failed to install) gives no empty pod list."""
    _kubectl(
        tmp_path, monkeypatch,
        [_flux("HelmRelease", "app", Ready=("False", "InstallFailed", "install retries exhausted"), Stalled=("True", "RetriesExceeded", "stalled"))],
        [_pod("ok", phase="Running", ready=True)],
    )
    assert stalled.main() == 1
    assert capsys.readouterr().out == "Flux reports a stalled resource:\n  HelmRelease/flux-system/app: install retries exhausted\n"
