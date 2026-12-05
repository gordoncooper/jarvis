"""Per-env kubeconfig: check-mode safe, only the server line rewritten, no secret printed, ~/.kube/config left alone."""

from __future__ import annotations

import stat
import subprocess
from pathlib import Path

import pytest
from ansible_role_proof import changed, failed_task, local_play, playbook, role_tasks
from conftest import require_cli

_LOOPBACK = "https://127.0.0.1:6443"
_SECRET = "SECRET-MARKER"
_SOURCE = f"""\
apiVersion: v1
kind: Config
clusters:
- cluster:
    certificate-authority-data: {_SECRET}
    server: {_LOOPBACK}
  name: default
users:
- name: default
  user:
    client-certificate-data: {_SECRET}
    client-key-data: {_SECRET}
    token: {_SECRET}
contexts:
- context:
    cluster: default
    user: default
  name: default
current-context: default
"""


def _kubeconfig(tmp_path: Path, *flags: str, source: str | None = _SOURCE) -> subprocess.CompletedProcess[str]:
    """The kubeconfig role for env fixture on control-1, run on this machine with source as the node's kubeconfig (None:
    the node has none), and tmp_path/home/.kube/jarvis-fixture.yaml as the controller's, as jarvis site passes it."""
    node_kubeconfig = tmp_path / "k3s.yaml"
    if source is not None:
        node_kubeconfig.write_text(source, encoding="utf-8")
    play_vars = {"jarvis_env": "fixture", "k3s_kubeconfig_path": str(node_kubeconfig),
                 "controller_kubeconfig_path": str(tmp_path / "home" / ".kube" / "jarvis-fixture.yaml")}
    play = local_play(tmp_path, role_tasks("kubeconfig"), hosts="all", vars=play_vars)
    inventory = ("-i", "control-1,", "-e", "ansible_connection=local")
    return playbook(play, *inventory, *flags, json=True)


def _modes(kube: Path) -> dict[str, int]:
    return {path.name: stat.S_IMODE(path.stat().st_mode) for path in (kube, *kube.iterdir())}


def test_kubeconfig_rewrites_server_and_hides_secrets(tmp_path: Path) -> None:
    """Rule: --check writes nothing. A run writes ~/.kube/jarvis-<env>.yaml (0600, in a 0700 ~/.kube that holds
    nothing else) with only the server line changed, and a second run changes nothing. No run prints a secret."""
    require_cli("ansible-playbook")
    kube = tmp_path / "home" / ".kube"
    kube.parent.mkdir()

    preview = _kubeconfig(tmp_path, "--check", "--diff")
    assert preview.returncode == 0, preview.output
    assert not kube.exists()

    first = _kubeconfig(tmp_path)
    assert first.returncode == 0, first.output
    assert _modes(kube) == {".kube": 0o700, "jarvis-fixture.yaml": 0o600}
    assert (kube / "jarvis-fixture.yaml").read_text(encoding="utf-8") == _SOURCE.replace(_LOOPBACK, "https://control-1:6443")

    second = _kubeconfig(tmp_path)
    assert second.returncode == 0, second.output
    assert changed(second) == {"control-1": 0}
    for run in (preview, first, second):
        assert _SECRET not in run.output, run.output


@pytest.mark.parametrize(
    ("source", "refusal"),
    [
        pytest.param(None, ("Require the node kubeconfig", "control-1 has no {node}, which the k3s server writes when it starts:"
                            " run jarvis site --env fixture without --tags (its k3s play), or check systemctl status k3s on"
                            " control-1."), id="no-node-kubeconfig"),
        pytest.param(_SOURCE.replace(_LOOPBACK, "https://kube.example:6443"), (
            "Fail when the kubeconfig server line did not change",
            "{node} on control-1 has no server line https://127.0.0.1:6443 to point at control-1."), id="server-line-unchanged"),
    ],
)
def test_kubeconfig_refuses_before_any_write(tmp_path: Path, source: str | None, refusal: tuple[str, str]) -> None:
    """Rule: a node with no kubeconfig, or one without the loopback server, fails the run with a message that says
    which, prints no secret, and leaves the runner's kubeconfig and ~/.kube as they were."""
    require_cli("ansible-playbook")
    kube = tmp_path / "home" / ".kube"
    kube.mkdir(parents=True)
    kube.chmod(0o700)
    runner_kubeconfig = kube / "jarvis-fixture.yaml"
    runner_kubeconfig.write_text("sentinel\n", encoding="utf-8")
    runner_kubeconfig.chmod(0o600)

    run = _kubeconfig(tmp_path, source=source)
    name, message = refusal
    assert run.returncode != 0 and failed_task(run) == (name, message.format(node=tmp_path / "k3s.yaml")), run.output
    assert _SECRET not in run.output, run.output
    assert runner_kubeconfig.read_text(encoding="utf-8") == "sentinel\n"
    assert _modes(kube) == {".kube": 0o700, "jarvis-fixture.yaml": 0o600}
