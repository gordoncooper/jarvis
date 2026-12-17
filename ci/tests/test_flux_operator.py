"""flux-operator Ansible role against a throwaway kube-apiserver (apiserver.py), with stand-ins for the Flux Operator's and Flux's CRDs."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import apiserver
import jinja2
import pytest
import yaml
from ansible_role_proof import (
    ANSIBLE_DIR,
    FLUX_OPERATOR_ROLE_DIR,
    FLUX_OPERATOR_ROLE_TASKS,
    LOCALHOST,
    changed,
    env_name,
    failed_task,
    fake_tool,
    load_cluster_vars,
    local_play,
    playbook,
    ran,
    role_tasks,
    said,
)
from conftest import require_cli

from jarvis.schema.values import defaults
from jarvis.secrets.age import new_key_in_memory
from support import REPO_ROOT, free_port, sample_root, yaml_docs

# Core's FluxInstance, the one group_vars gives every env.
FLUX_INSTANCE = REPO_ROOT / "core/flux/flux-instance.yaml"


def _tasks(tasks: list[dict]) -> list[dict]:
    """Each task, a block's own tasks in place of the block. No block in the role sets no_log."""
    return [inner for task in tasks for inner in (_tasks(task["block"]) if "block" in task else [task])]


def _task_documents() -> list[dict]:
    """Each task in the role's task files."""
    return [task for path in sorted(FLUX_OPERATOR_ROLE_TASKS.glob("*.yml"))
            for task in _tasks(yaml.safe_load(path.read_text(encoding="utf-8")))]


def test_sops_age_tasks_use_no_log() -> None:
    """A task touching the age key or a Secret's data prints it, or the key file is stat'ed other than once, on the controller."""
    secret_templates = [path.name for path in (FLUX_OPERATOR_ROLE_DIR / "templates").glob("*.j2")
                        if "kind: Secret" in path.read_text(encoding="utf-8")]
    needles = [needle.lower() for needle in (
        "SOPS_AGE_KEY_FILE",
        "flux_sops_age_key",
        "age private key",
        "age.agekey",
        # A lookup of a Secret returns its data.
        "kind: secret",
        "flux_sops_age_file_identities",
        "flux_sops_age_publics",
        "flux_sops_age_secret_identities",
        *secret_templates,
    )]
    tasks = [(task, yaml.safe_dump(task, sort_keys=False).lower()) for task in _task_documents()]
    # Each needle still names a task, so a rename can't empty the check.
    assert [needle for needle in needles if not any(needle in text for _, text in tasks)] == []
    # An assert or a WARN shows its message, which names no key; an import's own tasks are checked in their file.
    shown = ("ansible.builtin.assert", "ansible.builtin.import_tasks", "ansible.builtin.include_tasks")
    touching = [task for task, text in tasks if any(needle in text for needle in needles) and not any(key in task for key in shown)
                and not str(task.get("ansible.builtin.debug", {}).get("msg", "")).startswith("WARN ")]
    assert [task["name"] for task in touching if task.get("no_log") is not True] == []
    stat = next(task for task, _ in tasks if task["name"] == "Stat the age key file")
    assert {key: stat.get(key) for key in ("delegate_to", "become", "run_once")} == {
        "delegate_to": "localhost", "become": False, "run_once": True}


@pytest.mark.parametrize(
    ("check_mode", "tags", "runs"),
    [
        pytest.param(True, ["all"], False, id="check-untagged"),
        pytest.param(True, ["flux-operator"], True, id="check-tagged-flux-operator"),
        pytest.param(False, ["all"], True, id="not-a-check"),
    ],
)
def test_untagged_check_run_skips_the_flux_operator_play(check_mode: bool, tags: list[str], runs: bool) -> None:
    """An untagged --check run reaches the flux-operator role or its pre-task doesn't say so, or jarvis site --tags flux-operator, or a run that is not a check, skips it."""
    plays = yaml.safe_load((ANSIBLE_DIR / "site.yml").read_text(encoding="utf-8"))
    play, role = next((play, role) for play in plays for role in play.get("roles", [])
                      if isinstance(role, dict) and role["role"] == "flux-operator")
    says = next(task for task in play["pre_tasks"] if "ansible.builtin.debug" in task)
    facts = {"ansible_check_mode": check_mode, "ansible_run_tags": tags}
    when = jinja2.Environment().compile_expression
    assert (when(role["when"])(**facts), when(says["when"])(**facts)) == (runs, not runs)


# What the role reads and writes, by API path.
NS = "/api/v1/namespaces/flux-system"
OPERATOR = "/apis/apps/v1/namespaces/flux-system/deployments/flux-operator"
VIEW = "/apis/rbac.authorization.k8s.io/v1/clusterroles/flux-operator"
HOLD = "/api/v1/namespaces/kube-system/configmaps/backup-rebuild-hold"
INSTANCE = "/apis/fluxcd.controlplane.io/v1/namespaces/flux-system/fluxinstances/flux"
SOURCES = "/apis/source.toolkit.fluxcd.io/v1/namespaces/flux-system/gitrepositories"
ROOT = "/apis/kustomize.toolkit.fluxcd.io/v1/namespaces/flux-system/kustomizations/flux-system"


def _secret_path(name: str) -> str:
    return f"{NS}/secrets/{name}"


def _crd(group: str, kind: str, plural: str) -> dict:
    """A stand-in CRD that keeps any field: the operator's chart and the FluxInstance install the real ones."""
    return {
        "apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition", "metadata": {"name": f"{plural}.{group}"},
        "spec": {"group": group, "scope": "Namespaced",
                 "names": {"kind": kind, "plural": plural, "singular": kind.lower(), "listKind": f"{kind}List"},
                 "versions": [{"name": "v1", "served": True, "storage": True,
                               "schema": {"openAPIV3Schema": {"type": "object", "x-kubernetes-preserve-unknown-fields": True}}}]},
    }


_CRDS = (
    _crd("fluxcd.controlplane.io", "FluxInstance", "fluxinstances"),
    _crd("source.toolkit.fluxcd.io", "GitRepository", "gitrepositories"),
    _crd("kustomize.toolkit.fluxcd.io", "Kustomization", "kustomizations"),
)
_PLURALS = {crd["spec"]["names"]["kind"]: crd["spec"]["names"]["plural"] for crd in _CRDS}


def _get(api: apiserver.Api, path: str) -> dict | None:
    status, answer = api.request("GET", path)
    if status == 404:
        return None
    assert status == 200, answer
    return json.loads(answer)


def _post(api: apiserver.Api, path: str, doc: dict) -> dict:
    status, answer = api.request("POST", path, doc)
    assert status == 201, answer
    return json.loads(answer)


@pytest.fixture(scope="module")
def server():
    admin = apiserver.token()
    with apiserver.serve({admin: "proof,proof,system:masters"}) as (port, work):
        api = apiserver.Api(port, admin)
        for crd in _CRDS:
            _post(api, "/apis/apiextensions.k8s.io/v1/customresourcedefinitions", crd)
        apiserver.eventually(lambda: api.request("GET", INSTANCE)[0] == 404, "the stand-in CRDs to be served")
        api.config = api.kubeconfig(work / "kubeconfig")
        yield api


@pytest.fixture
def api(server: apiserver.Api) -> apiserver.Api:
    """The server with flux-system present and nothing the role writes in it."""
    for path in (*_chart(), HOLD, INSTANCE, ROOT, f"{SOURCES}/flux-system", f"{SOURCES}/core",
                 _secret_path("sops-age"), _secret_path("flux-deploy-key")):
        assert server.request("DELETE", path)[0] in (200, 202, 404)
    if _get(server, NS) is None:
        _post(server, "/api/v1/namespaces", {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "flux-system"}})
    return server


def _unreachable(tmp_path: Path) -> Path:
    """A kubeconfig whose server does not answer."""
    return apiserver.Api(free_port(), "none").kubeconfig(tmp_path / "unreachable.kubeconfig")


def _operator_running(api: apiserver.Api) -> None:
    """The operator's Deployment, Available, as the chart and a kubelet would leave it."""
    labels = {"app.kubernetes.io/name": "flux-operator"}
    doc = _post(api, OPERATOR.rsplit("/", 1)[0], {
        "apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "flux-operator", "namespace": "flux-system"},
        "spec": {"selector": {"matchLabels": labels},
                 "template": {"metadata": {"labels": labels}, "spec": {"containers": [{"name": "manager", "image": "operator"}]}}},
    })
    doc["status"] = {"conditions": [{"type": "Available", "status": "True", "reason": "MinimumReplicasAvailable"}]}
    status, answer = api.request("PUT", OPERATOR + "/status", doc)
    assert status == 200, answer


def _root_source(api: apiserver.Api) -> None:
    _post(api, SOURCES, {"apiVersion": "source.toolkit.fluxcd.io/v1", "kind": "GitRepository",
                         "metadata": {"name": "flux-system", "namespace": "flux-system"}, "spec": {}})


def _seal_sops_age(api: apiserver.Api, content: str) -> int:
    """flux-system/sops-age holding content; returns its resourceVersion."""
    doc = _post(api, f"{NS}/secrets", {
        "apiVersion": "v1", "kind": "Secret", "metadata": {"name": "sops-age", "namespace": "flux-system"},
        "data": {"age.agekey": base64.b64encode(content.encode()).decode()},
    })
    return int(doc["metadata"]["resourceVersion"])


def _secret_data(api: apiserver.Api, name: str) -> dict[str, str] | None:
    doc = _get(api, _secret_path(name))
    if doc is None:
        return None
    return {key: base64.b64decode(value).decode() for key, value in (doc.get("data") or {}).items()}


def _version(api: apiserver.Api, path: str) -> int:
    """The object's resourceVersion: etcd's revision when it was last written, so later writes count higher."""
    doc = _get(api, path)
    assert doc is not None, path
    return int(doc["metadata"]["resourceVersion"])


def _role(tmp_path: Path, kubeconfig: Path | None, *args: object, tasks_from: tuple[str, ...] = (),
          env: dict[str, str] | None = None, json: bool = True, shown: bool = False) -> subprocess.CompletedProcess[str]:
    """Run the flux-operator role (or its tasks_from files in order) on localhost against kubeconfig's server alone; shown runs it again as jarvis site prints it."""
    require_cli("ansible-playbook")
    tasks = "".join(role_tasks("flux-operator", name) for name in tasks_from) or role_tasks("flux-operator")
    config = str(kubeconfig or "/nonexistent/kubeconfig")
    # kubernetes.core reads these when a task names no kubeconfig; the full role names it.
    reach = {"K8S_AUTH_KUBECONFIG": config, "KUBECONFIG": config, "SOPS_AGE_KEY_FILE": None,
             **{key: None for key in os.environ if key.lower() in ("https_proxy", "http_proxy", "all_proxy")},
             **(env or {})}
    argv = (local_play(tmp_path, tasks), *LOCALHOST, "-e", f"ansible_python_interpreter={sys.executable}", *args)
    run = playbook(*argv, env=reach, json=json)
    if shown:
        # A refusal changes nothing, so this run meets the same state, and prints as jarvis site's does.
        again = playbook(*argv, env=reach)
        assert again.returncode == run.returncode, again.output
        run.output += again.output
    return run


def _flux_operator_extra(kubeconfig: Path) -> list[str]:
    """What jarvis site passes the role from the sample env's cluster-vars; a wait that cannot pass fails in seconds."""
    cluster = load_cluster_vars()
    return ["-e", json.dumps({
        "k3s_kubeconfig_path": str(kubeconfig),
        **{key: cluster[key] for key in ("jarvis_env", "flux_git_repo_url", "flux_git_ref")},
        "flux_operator_crd_wait_timeout": 20, "flux_operator_rollout_wait_timeout": 20, "flux_crd_wait_timeout": 20,
    })]


def _backup_inventory(tmp_path: Path) -> Path:
    path = tmp_path / "backup-hosts.yml"
    path.write_text(
        "all:\n"
        "  children:\n"
        "    backup:\n"
        "      hosts:\n"
        "        backup-host:\n"
        "          ansible_connection: local\n"
        f"          ansible_python_interpreter: {sys.executable}\n",
        encoding="utf-8",
    )
    return path


def _key_vars(keyfile: Path, *recipients: str) -> list[str]:
    """What jarvis site resolves for the role: the working key's path and the env's recipients."""
    return ["-e", json.dumps({"sops_age_key_file": str(keyfile), "sops_age_recipients": list(recipients)})]


def test_a_converged_cluster_changes_nothing(api: apiserver.Api, tmp_path: Path) -> None:
    """A check run or a real run on a converged cluster needs the age key or changes something (fix a3b13f4)."""
    _operator_running(api)
    _seal_sops_age(api, "an existing key")
    _root_source(api)
    for flags in (("--check",), ()):
        run = _role(tmp_path, api.config, *flags, "-i", _backup_inventory(tmp_path), *_flux_operator_extra(api.config),
                    *_key_vars(tmp_path / "missing-age-key"))
        assert run.returncode == 0 and changed(run) == {"localhost": 0}, run.output
    assert _get(api, INSTANCE) is None


_SOPS_ENV = "env-test"
# The task that reads the key file's identities. A refusal checks it never ran; a new sops-age, that it did.
_DERIVE = "Derive the public key of each identity in the age private key file"


def _sops_age(kubeconfig: Path, tmp_path: Path, keyfile: Path, *recipients: str,
              env: dict[str, str] | None = None, shown: bool = False) -> subprocess.CompletedProcess[str]:
    """sops_age.yml's checks, then sops_age_secret.yml's create."""
    return _role(tmp_path, kubeconfig, "-e", f"jarvis_env={_SOPS_ENV}", *_key_vars(keyfile, *recipients),
                 tasks_from=("sops_age.yml", "sops_age_secret.yml"), env=env, shown=shown)


@pytest.mark.parametrize(
    ("tasks_from", "refusal"),
    [
        pytest.param(("sops_age.yml", "sops_age_secret.yml"), (
            "Require an age private key when the sops-age secret is absent",
            "Set SOPS_AGE_KEY_FILE or age_key_file to the age private key on the controller before running flux-operator"
            " (bootstrap secret flux-system/sops-age)."), id="sops-age"),
        pytest.param(("sops_age_key_file.yml", "deploy_key.yml"), (
            "Require the age private key to decrypt the deploy key",
            "flux-system/flux-deploy-key is absent and decrypting sealed needs the age key. Set SOPS_AGE_KEY_FILE or"
            " age_key_file."), id="deploy-key"),
    ],
)
def test_a_run_without_the_age_key_refuses_while_its_secret_is_absent(
    api: apiserver.Api, tmp_path: Path, tasks_from: tuple[str, ...], refusal: tuple[str, str]
) -> None:
    """While sops-age or the deploy key is absent, a run without the age key file refuses before any change."""
    run = _role(tmp_path, api.config, "-e", json.dumps({"jarvis_env": _SOPS_ENV, "flux_deploy_key_file": str(tmp_path / "sealed")}),
                *_key_vars(tmp_path / "missing-age-key"), tasks_from=tasks_from)
    assert run.returncode != 0 and failed_task(run) == refusal, run.output
    assert (_get(api, _secret_path("sops-age")), _get(api, _secret_path("flux-deploy-key"))) == (None, None)


class _Identity(NamedTuple):
    line: str  # AGE-SECRET-KEY-1..., as the key file holds it
    public: str  # age1..., the recipient


def _identity() -> _Identity:
    """A throwaway age identity, made as jarvis init makes one. Nothing is printed."""
    require_cli("age-keygen")
    return _Identity(*new_key_in_memory())


def _key_file(tmp_path: Path, *identities: _Identity) -> Path:
    """A key file in age-keygen's layout: comment lines, then each identity."""
    path = tmp_path / "keys.txt"
    body = "".join(f"# created: 2026-01-01T00:00:00Z\n# public key: {public}\n{line}\n" for line, public in identities)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o600)
    return path


@pytest.mark.parametrize(
    "keys",
    [
        # The working key last, behind another key and the recovery key: it is chosen as the rule's first recipient,
        # wherever it stands in the file.
        pytest.param(("other", "recovery", "working"), id="recovery-key-too"),
        pytest.param(("other", "working"), id="working-key-only"),
    ],
)
def test_new_sops_age_holds_the_working_identity_alone(api: apiserver.Api, tmp_path: Path, keys: tuple[str, ...]) -> None:
    """A new sops-age holds more than the working key's identity, so the recovery key reaches the cluster, or an identity prints."""
    ids = {name: _identity() for name in ("other", "working", "recovery")}
    run = _sops_age(api.config, tmp_path, _key_file(tmp_path, *[ids[name] for name in keys]),
                    ids["working"].public, ids["recovery"].public)
    assert run.returncode == 0 and changed(run) == {"localhost": 1}, run.output
    assert ran(run, _DERIVE) == {"localhost": "ok"}
    assert _secret_data(api, "sops-age") == {"age.agekey": ids["working"].line}
    assert _get(api, _secret_path("sops-age"))["metadata"]["annotations"] == {"kustomize.toolkit.fluxcd.io/reconcile": "disabled"}
    assert [name for name, identity in ids.items() if identity.line in run.output] == []


_OVERWRITE = "Warn of an existing sops-age secret without the key file's identity"
_OVERWRITE_SAID = ("WARN flux-system/sops-age does not hold the env's key from the age key file {keyfile}, and may be the only"
                   " copy of the key Flux decrypts with. Going on: it is left as it is. Do not delete it; docs/secrets.md,"
                   " Recovery 2, copies it back.")
_MORE = "Warn of a sops-age secret that holds another key too"
_MORE_SAID = ("WARN flux-system/sops-age holds an age identity besides the env's working key: on an env recovered with its"
              " recovery key before this release, that is the recovery key, in etcd and its snapshots. Going on: Flux decrypts"
              " with either. docs/secrets.md, Recovery 5, takes it out.")


@pytest.mark.parametrize(
    ("existing", "warned"),
    [
        pytest.param("{keyfile}", {}, id="as-the-key-file-holds-it"),
        pytest.param("{working.line}", {}, id="working-identity-only"),
        # What a recovery with the recovery key left there before this release.
        pytest.param("{working.line}\n{recovery.line}", {_MORE: _MORE_SAID}, id="recovery-identity-too"),
        pytest.param("{recovery.line}", {_OVERWRITE: _OVERWRITE_SAID}, id="recovery-identity-only"),
        pytest.param("# public key: {other.public}\n{other.line}", {_OVERWRITE: _OVERWRITE_SAID}, id="another-identity"),
        # Two keys, neither the working key: one WARN, not one besides a working key that isn't there.
        pytest.param("{other.line}\n{recovery.line}", {_OVERWRITE: _OVERWRITE_SAID}, id="two-other-identities"),
    ],
)
def test_existing_sops_age_is_left_untouched_and_warned_of_unless_it_holds_the_working_identity_alone(
    api: apiserver.Api, tmp_path: Path, existing: str, warned: dict[str, str]
) -> None:
    """An existing sops-age is changed, or one not holding the working identity alone passes without a WARN, or an identity prints."""
    ids = {name: _identity() for name in ("other", "working", "recovery")}
    keyfile = _key_file(tmp_path, ids["working"])
    version = _seal_sops_age(api, existing.format(keyfile=keyfile.read_text(encoding="utf-8"), **ids))
    run = _sops_age(api.config, tmp_path, keyfile, ids["working"].public, ids["recovery"].public, shown=True)
    assert (run.returncode, failed_task(run)) == (0, None), run.output
    assert {task: said(run, task) for task in (_OVERWRITE, _MORE)} == {
        task: {"localhost": warned[task].format(keyfile=keyfile) if task in warned else "skipped"}
        for task in (_OVERWRITE, _MORE)}
    assert changed(run) == {"localhost": 0} and _version(api, _secret_path("sops-age")) == version
    assert [name for name, identity in ids.items() if identity.line in run.output] == []


@pytest.mark.parametrize("held", [pytest.param("other", id="another-key"), pytest.param("recovery", id="recovery-key-only")])
def test_key_file_without_the_working_identity_refuses_before_the_operator_install(
    api: apiserver.Api, tmp_path: Path, held: str
) -> None:
    """A key file without the working key reaches the operator lookup, Helm or a cluster write."""
    ids = {name: _identity() for name in ("other", "working", "recovery")}
    keyfile = _key_file(tmp_path, ids[held])
    helm_log = tmp_path / "helm.log"
    fake_tool(tmp_path / "bin", "helm", f"#!/bin/bash\nprintf '%s\\n' \"$*\" >> {helm_log}\n")
    run = _role(tmp_path, api.config, *_flux_operator_extra(api.config), *_key_vars(keyfile, ids["working"].public,
                ids["recovery"].public), env={"PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}"}, shown=True)
    assert run.returncode != 0 and failed_task(run) == (
        "Refuse a key file without the env's working key",
        f"No identity in the age key file {keyfile} is the env's working key ({ids['working'].public}, the first age recipient"
        f" for envs/{load_cluster_vars()['jarvis_env']}/secrets/ in .sops.yaml). Point SOPS_AGE_KEY_FILE or age_key_file at"
        " this env's working key. If the working key is lost and the file holds the recovery key, run jarvis secrets --env"
        f" {load_cluster_vars()['jarvis_env']} --rotate age first (docs/secrets.md, Recovery)."), run.output
    assert changed(run) == {"localhost": 0} and ran(run, "Check whether Flux Operator deployment exists") == {}
    assert (helm_log.exists(), _get(api, _secret_path("sops-age"))) == (False, None)
    assert [name for name, identity in ids.items() if identity.line in run.output] == []


def test_missing_age_keygen_is_named_before_no_log(api: apiserver.Api, tmp_path: Path) -> None:
    """A missing age-keygen fails inside the no_log block, hiding its name (fix bd1d2be)."""
    ansible_playbook = Path(require_cli("ansible-playbook"))
    keyfile = tmp_path / "age.key"
    keyfile.write_text("not-read\n", encoding="utf-8")
    keyfile.chmod(0o600)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    # Hide age-keygen only. ansible-playbook stays, including when it lives
    # outside /bin and /usr/bin, which is where CI's venv puts it.
    for directory in (Path("/bin"), Path("/usr/bin"), ansible_playbook.parent):
        if not directory.is_dir():
            continue
        for entry in directory.iterdir():
            dest = bindir / entry.name
            # /bin is often /usr/bin, so each entry comes twice; is_symlink, unlike exists, also
            # sees a link already made to a dangling one (ubuntu-26.04's grub-ntldr-img).
            if entry.name == "age-keygen" or dest.is_symlink():
                continue
            dest.symlink_to(entry)
    if not (bindir / "ansible-playbook").exists():
        (bindir / "ansible-playbook").symlink_to(ansible_playbook)
    run = _role(tmp_path, api.config, *_key_vars(keyfile), tasks_from=("sops_age.yml",), env={"PATH": str(bindir)})
    assert run.returncode != 0 and failed_task(run) == (
        "Require age-keygen on the controller",
        "age-keygen is not on PATH. Install age-keygen before flux-operator. A missing binary would otherwise fail"
        " inside a no_log task.",
    ), run.output
    assert ran(run, _DERIVE) == {}
    assert "not-read" not in run.output


def test_sops_age_is_made_from_a_key_file_not_0600(api: apiserver.Api, tmp_path: Path) -> None:
    """An age key file not mode 0600 stops the role, an identity prints, or the role warns of it again (the opening play warns once a run)."""
    identity = _identity()
    keyfile = _key_file(tmp_path, identity)
    keyfile.chmod(0o644)
    run = _sops_age(api.config, tmp_path, keyfile, identity.public, shown=True)
    assert (run.returncode, failed_task(run)) == (0, None), run.output
    assert said(run, "Warn of an age key file that is not mode 0600 and owned by the runner") == {}
    assert ran(run, _DERIVE) == {"localhost": "ok"}
    assert (_secret_data(api, "sops-age"), identity.line in run.output) == ({"age.agekey": identity.line}, False)


def test_sops_age_lookup_error_does_not_bootstrap(tmp_path: Path) -> None:
    """An API that does not answer reads as an absent secret, so the role reads the key (fix d191dcd)."""
    sentinel = "SENTINEL-AGE-KEY-NOT-READ"
    keyfile = tmp_path / "age.key"
    keyfile.write_text(sentinel + "\n", encoding="utf-8")
    keyfile.chmod(0o600)
    run = _sops_age(_unreachable(tmp_path), tmp_path, keyfile)
    assert run.returncode != 0 and ran(run, "Reach the Kubernetes API") == {"localhost": "failed"}, run.output
    assert ran(run, "Check whether flux-system sops-age secret exists") == {} and sentinel not in run.output


# Ansible's become runs sudo -H -S -n -u root <command>: this one runs the command as this user.
_SUDO = '#!/bin/sh\nwhile [ "${1#-}" != "$1" ]; do [ "$1" = -u ] && shift; shift; done\nexec "$@"\n'


def _sync_file() -> Path:
    return sample_root() / "envs" / env_name() / "flux" / "sync.yaml"


# A backup host's restic tree: one PVC repository and one that is not.
_RESTIC = ("ns-demo/pvc-drill", "ns-decoy/notpvc")


def _instance_extra(kubeconfig: Path, tmp_path: Path, *repos: str) -> list[str]:
    """instance.yml's inputs: core's FluxInstance, the sample env's sync.yaml, and a backup host holding restic repos."""
    for repo in repos:
        (tmp_path / "backup" / "restic" / repo).mkdir(parents=True)
        (tmp_path / "backup" / "restic" / repo / "config").write_text("repo\n", encoding="utf-8")
    return [
        *_flux_operator_extra(kubeconfig), "-i", _backup_inventory(tmp_path),
        "-e", f"backup_path={tmp_path / 'backup'}", "-e", f"ansible_become_exe={fake_tool(tmp_path / 'bin', 'sudo', _SUDO)}",
        "-e", f"flux_instance_file={FLUX_INSTANCE}", "-e", f"flux_sync_file={_sync_file()}",
    ]


def _path(doc: dict) -> str:
    meta = doc["metadata"]
    return f"/apis/{doc['apiVersion']}/namespaces/{meta['namespace']}/{_PLURALS[doc['kind']]}/{meta['name']}"


def _as_applied(api: apiserver.Api, doc: dict) -> dict | None:
    """The API's copy of a Flux object, with only the fields doc sets."""
    meta = doc["metadata"]
    found = _get(api, _path(doc))
    return found and {**{key: found[key] for key in doc}, "metadata": {key: found["metadata"].get(key) for key in meta}}


def test_rerun_with_root_source_present_does_not_set_rebuild_hold(api: apiserver.Api, tmp_path: Path) -> None:
    """Restic data on the backup host sets the rebuild hold, or applies something, once Flux syncs."""
    _root_source(api)
    run = _role(tmp_path, api.config, *_instance_extra(api.config, tmp_path, *_RESTIC), tasks_from=("instance.yml",))
    assert run.returncode == 0 and changed(run) == {"localhost": 0}, run.output
    assert (_get(api, HOLD), _get(api, INSTANCE)) == (None, None)


def test_fresh_cluster_sets_the_hold_then_applies_the_flux_instance_and_root_source(api: apiserver.Api, tmp_path: Path) -> None:
    """A new cluster misses the rebuild hold for the backup host's repositories, or applies the FluxInstance or sync.yaml out of order or altered."""
    run = _role(tmp_path, api.config, *_instance_extra(api.config, tmp_path, *_RESTIC), tasks_from=("instance.yml",))
    assert run.returncode == 0, run.output
    assert _get(api, HOLD)["data"] == {"repos": "ns-demo/pvc-drill\n"}
    docs = [*yaml_docs(FLUX_INSTANCE), *yaml_docs(_sync_file())]
    assert [_as_applied(api, doc) for doc in docs] == docs
    assert _version(api, HOLD) < _version(api, INSTANCE) < _version(api, f"{SOURCES}/flux-system") <= _version(api, ROOT)


def test_fresh_cluster_over_a_backup_host_without_restic_data_sets_no_hold(api: apiserver.Api, tmp_path: Path) -> None:
    """A new cluster over a backup host with no restic data gets a rebuild hold, which would pause every backup."""
    run = _role(tmp_path, api.config, *_instance_extra(api.config, tmp_path), tasks_from=("instance.yml",))
    assert run.returncode == 0, run.output
    assert (_get(api, HOLD), _get(api, ROOT) is not None) == (None, True)


def _applied(api: apiserver.Api, path: str, doc: dict, manager: str) -> None:
    """doc applied server-side at path by manager, as a Flux controller or the Helm CLI applies it."""
    status, answer = api.request("PATCH", f"{path}?fieldManager={manager}&force=true", doc, content_type="application/apply-patch+yaml")
    assert status in (200, 201), answer


def test_a_field_the_render_drops_leaves_the_cluster(api: apiserver.Api, tmp_path: Path) -> None:
    """A field the render drops from the FluxInstance or sync.yaml stays in a cluster the role made, since another manager owns it too."""
    docs = [*yaml_docs(FLUX_INSTANCE), *yaml_docs(_sync_file())]
    older = [{**doc, "spec": {**doc["spec"], "dropped": "yes"}} for doc in docs]

    def holding() -> list[str]:
        return [doc["kind"] for doc in docs if "dropped" in _get(api, _path(doc))["spec"]]

    instance, sync = tmp_path / "flux-instance.yaml", tmp_path / "sync.yaml"
    instance.write_text(yaml.safe_dump(older[0]), encoding="utf-8")
    sync.write_text(yaml.safe_dump_all(older[1:]), encoding="utf-8")
    run = _role(tmp_path, api.config, *_instance_extra(api.config, tmp_path), "-e", f"flux_instance_file={instance}",
                "-e", f"flux_sync_file={sync}", tasks_from=("instance.yml",))  # fmt: skip
    assert run.returncode == 0 and holding() == [doc["kind"] for doc in docs], run.output
    for doc in docs:
        _applied(api, _path(doc), doc, "kustomize-controller")
    assert holding() == []


def test_root_source_lookup_error_does_not_set_the_hold(tmp_path: Path) -> None:
    """An API that does not answer is not a new cluster: the root source lookup fails before the hold role runs."""
    unreachable = _unreachable(tmp_path)
    run = _role(tmp_path, unreachable, *_instance_extra(unreachable, tmp_path, *_RESTIC), tasks_from=("instance.yml",))
    assert run.returncode != 0 and ran(run, "Check whether the root GitRepository exists") == {"localhost": "failed"}, run.output
    assert ran(run, "Stat restic data on the backup host") == {}


# The schema's default for flux_known_hosts, which jarvis site passes.
_GITHUB_KEY = defaults("cluster-vars")["flux_known_hosts"]


def test_deploy_key_secret_is_made_once_and_its_known_hosts_kept_current(api: apiserver.Api, tmp_path: Path) -> None:
    """The deploy key Secret is made again, loses its identity on a host-key update, needs the age key after the first run, or prints the key."""
    require_cli("sops")
    from jarvis.secrets.sops import encrypt_secret_to_file

    identity = _identity()
    instance = tmp_path / "instance"
    (instance / "envs" / _SOPS_ENV).mkdir(parents=True)
    rule = {"path_regex": f"envs/{_SOPS_ENV}/secrets/.*\\.sops\\.yaml$", "encrypted_regex": "^(data|stringData)$",
            "age": identity.public}
    (instance / ".sops.yaml").write_text(yaml.safe_dump({"creation_rules": [rule]}), encoding="utf-8")
    private = "-----BEGIN OPENSSH PRIVATE KEY-----\nfixture\n-----END OPENSSH PRIVATE KEY-----"
    encrypt_secret_to_file(
        repo_root=instance, env=_SOPS_ENV, name="flux-deploy-key", sops_bin="sops",
        document={"apiVersion": "v1", "kind": "Secret",
                  "metadata": {"name": "flux-deploy-key", "namespace": "flux-system"},
                  "stringData": {"identity": private}},
    )
    sealed = instance / "envs" / _SOPS_ENV / "secrets" / "flux-deploy-key.sops.yaml"
    rotated = "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIRotatedFixtureKeyForTheTestOnly"
    versions, data, counts = [], [], []
    # The key is multi-line: JSON prints it escaped, and a Secret's data comes back in base64, so all three forms are
    # checked. Only the first run has the age key, so a second create would fail to decrypt.
    for keyfile, known_hosts in ((_key_file(tmp_path, identity), _GITHUB_KEY), (tmp_path / "missing-age-key", _GITHUB_KEY),
                                 (tmp_path / "missing-age-key", rotated)):
        deploy_key = ["-e", json.dumps({"flux_deploy_key_file": str(sealed), "flux_known_hosts": known_hosts})]
        run = _role(tmp_path, api.config, *deploy_key, *_key_vars(keyfile), tasks_from=("sops_age_key_file.yml", "deploy_key.yml"))
        forms = (private, json.dumps(private)[1:-1], base64.b64encode(private.encode()).decode())
        assert run.returncode == 0 and [form for form in forms if form in run.output] == [], run.output
        versions.append(_version(api, _secret_path("flux-deploy-key")))
        data.append(_secret_data(api, "flux-deploy-key"))
        counts.append(changed(run))
    assert (versions[0] == versions[1] < versions[2], counts) == (True, [{"localhost": 1}, {"localhost": 0}, {"localhost": 1}]), versions
    assert data == [{"identity": private, "known_hosts": _GITHUB_KEY}] * 2 + [{"identity": private, "known_hosts": rotated}]
    secret = _get(api, _secret_path("flux-deploy-key"))
    assert secret["metadata"]["annotations"] == {"kustomize.toolkit.fluxcd.io/reconcile": "disabled"}


def _release() -> dict[str, dict]:
    """The Flux Operator's OCIRepository and HelmRelease in core, by kind: the release Flux reconciles."""
    folder = REPO_ROOT / "core/platform/flux-operator"
    return {doc["kind"]: doc["spec"] for name in ("oci-repository.yaml", "helmrelease.yaml") for doc in yaml_docs(folder / name)}


def _chart(image: str = "operator", **annotations: str) -> dict[str, dict]:
    """Some of the operator chart's objects, by API path, one of them cluster-wide, each with annotations."""
    labels = {"app.kubernetes.io/name": "flux-operator", "app.kubernetes.io/instance": "flux-operator"}
    meta = {"name": "flux-operator", "labels": labels, **({"annotations": annotations} if annotations else {})}
    pod = {"metadata": {"labels": labels}, "spec": {"containers": [{"name": "manager", "image": image}]}}
    ours = {**meta, "namespace": "flux-system"}
    return {
        f"{NS}/serviceaccounts/flux-operator": {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": ours},
        VIEW: {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRole", "metadata": meta, "rules": []},
        OPERATOR: {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": ours,
                   "spec": {"selector": {"matchLabels": labels}, "template": pod}},
    }


def _helm(tmp_path: Path, chart: dict[str, dict]) -> tuple[dict[str, str], Path]:
    """(an environment whose helm renders chart, the file it keeps its arguments and stdin in)."""
    (tmp_path / "chart.yaml").write_text(yaml.safe_dump_all(chart.values()), encoding="utf-8")
    log = tmp_path / "helm.log"
    fake_tool(tmp_path / "bin", "helm", f'#!/bin/sh\necho "$*" >> {log}\ncat >> {log}\ncat {tmp_path / "chart.yaml"}\n')
    return {"PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}"}, log


@contextlib.contextmanager
def _kubelet(api: apiserver.Api) -> Iterator[None]:
    """The operator's Deployment turns Available once it is there, as its pod would make it."""
    done = threading.Event()

    def watch() -> None:
        while not done.wait(0.2):
            if (doc := _get(api, OPERATOR)) and not doc["status"].get("conditions"):
                doc["status"] = {"conditions": [{"type": "Available", "status": "True"}]}
                api.request("PUT", OPERATOR + "/status", doc)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


@pytest.mark.parametrize(("reachable", "lookup"), [pytest.param(True, "ok", id="absent"), pytest.param(False, "failed", id="unreachable")])
def test_operator_lookup_installs_only_when_absent(api: apiserver.Api, tmp_path: Path, reachable: bool, lookup: str) -> None:
    """An absent operator isn't installed from core's chart pin by digest with its HelmRelease's values, or an API that does not answer installs it (fix d191dcd)."""
    env, log = _helm(tmp_path, _chart())
    config = api.config if reachable else _unreachable(tmp_path)
    with _kubelet(api):
        run = _role(tmp_path, config, *_flux_operator_extra(config), tasks_from=("chart_pin.yml", "operator.yml"), env=env)
    assert (run.returncode == 0) is reachable and ran(run, "Check whether Flux Operator deployment exists") == {
        "localhost": lookup}, run.output
    if not reachable:
        assert not log.exists()
        return
    called, values = log.read_text(encoding="utf-8").splitlines()
    chart = _release()["OCIRepository"]
    assert called == f"template flux-operator {chart['url']}@{chart['ref']['digest']} --namespace flux-system --values -"
    assert json.loads(values) == _release()["HelmRelease"]["values"]
    assert [path for path in _chart() if _get(api, path) is None] == []


def test_a_failed_take_over_never_uninstalls_the_operator() -> None:
    """helm-controller's default for a failed install uninstalls the running operator the role applied, before each retry."""
    assert _release()["HelmRelease"]["install"] == {"strategy": {"name": "RetryOnFailure", "retryInterval": "1m"}}


@pytest.mark.parametrize("made", ["new-cluster", "by-the-helm-cli", "by-the-helm-cli-alone"])
def test_a_field_the_operators_chart_drops_leaves_the_cluster(api: apiserver.Api, tmp_path: Path, made: str) -> None:
    """A field a later chart drops stays, on a new cluster or one whose chart the Helm CLI installed, or the role undoes an install helm-controller hasn't taken over yet."""
    older, chart = _chart(dropped="yes"), _chart()

    def holding() -> list[str]:
        return [path for path in chart if "dropped" in (_get(api, path)["metadata"].get("annotations") or {})]

    if made != "new-cluster":
        for path, doc in older.items():
            _applied(api, path, doc, "helm")
        if made == "by-the-helm-cli":
            # Flux took the release over, then moved its chart, before jarvis up runs.
            for path in older:
                _applied(api, path, older[path], "helm-controller")
                _applied(api, path, chart[path], "helm-controller")
        else:
            # helm-controller has touched each, without applying it whole.
            for path in older:
                status, answer = api.request("PATCH", f"{path}?fieldManager=helm-controller", {"metadata": {"labels": {"touched": "yes"}}},
                                             content_type="application/merge-patch+json")
                assert status == 200, answer
        assert holding() == list(chart)
    env, _log = _helm(tmp_path, older)
    with _kubelet(api):
        run = _role(tmp_path, api.config, *_flux_operator_extra(api.config), tasks_from=("chart_pin.yml", "operator.yml"), env=env)
    assert run.returncode == 0 and holding() == ([] if made == "by-the-helm-cli" else list(chart)), run.output
    if made == "by-the-helm-cli":
        again = _role(tmp_path, api.config, *_flux_operator_extra(api.config), tasks_from=("operator.yml",))
        assert again.returncode == 0 and changed(again) == {"localhost": 0}, again.output
    if made == "new-cluster":
        for path, doc in chart.items():
            _applied(api, path, doc, "helm-controller")
        assert holding() == []


def test_a_deleted_operator_comes_back_over_what_the_helm_cli_left(api: apiserver.Api, tmp_path: Path) -> None:
    """docs/backups.md's repair, the operator's Deployment deleted, stops at a field the Helm CLI still owns with another value."""
    for path, doc in _chart(kept="old").items():
        _applied(api, path, doc, "helm")
    assert api.request("DELETE", OPERATOR)[0] == 200
    env, _log = _helm(tmp_path, _chart(image="moved", kept="new"))
    with _kubelet(api):
        run = _role(tmp_path, api.config, *_flux_operator_extra(api.config), tasks_from=("chart_pin.yml", "operator.yml"), env=env)
    assert run.returncode == 0, run.output
    assert {path: _get(api, path)["metadata"]["annotations"]["kept"] for path in _chart()} == dict.fromkeys(_chart(), "new")
