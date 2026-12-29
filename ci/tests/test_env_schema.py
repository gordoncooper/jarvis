"""Env schema validator: the rules that span an env's fields or files, and .sops.yaml's."""

from __future__ import annotations

import importlib
import json
import os
import runpy
import sys
from pathlib import Path

import pytest
import yaml
from ansible.errors import ExitCode

import jarvis.schema.env as env_schema
from jarvis.env import runtime
from jarvis.features import ROWS, folder
from jarvis.features.app_hosting import check
from jarvis.node import site
from jarvis.render import env as render
from jarvis.schema import values as _values
from jarvis.schema.env import ValidationError, validate_env_tree, validate_one_env
from jarvis.secrets import age, encrypt, mint
from support import (
    FIXTURE_RECIPIENT,
    REPO_ROOT,
    SEALED_PLACEHOLDER,
    _valid_cluster_vars,
    _write_env,
    copy_sample,
    no_match,
    set_switches,
    yaml_error,
)

CLUSTER_VARS = "envs/env-test/values/cluster-vars.yaml"
DEFAULTS = _values.defaults(_values.CLUSTER_VARS)
OPTIONAL_KEYS = ("k3s_version", "k3s_sha256")
LAN_ROOT = "ssh://git@git.example.lan/o/r"
NO_LAN_KEY = "flux_known_hosts holds no key for git.example.lan, the host of flux_git_repo_url"
RULE = age.creation_rule("env-test", [FIXTURE_RECIPIENT])
# Rules of an operator's own: one that matches every file, as one with no path_regex does, and one for files outside envs/.
EVERY_FILE, NO_REGEX = {"path_regex": ".*", "age": FIXTURE_RECIPIENT}, {"age": FIXTURE_RECIPIENT}
ELSEWHERE = {"path_regex": "^laptop/", "pgp": "0123456789ABCDEF"}
TAKES = ("comes before the one for envs/env-test/secrets/ and takes envs/env-test/secrets/{}, since sops seals by the first that matches;"
         " move it below")


def _problems(root: Path, env: str | None = None) -> list[str]:
    """What validate_env_tree refuses in root, or validate_one_env (jarvis node apply's) for env; [] when it passes."""
    try:
        validate_env_tree(root) if env is None else validate_one_env(root, env)
    except ValidationError as error:
        return error.messages
    return []


def _env_with(root: Path, change: dict) -> dict:
    """A valid env-test with change made to its cluster-vars (None leaves a key out) and an ssh:// root's deploy key sealed; returns the cluster-vars."""
    cluster_vars = {key: value for key, value in {**_valid_cluster_vars(), **change}.items() if value is not None}
    env = _write_env(root, cluster_vars=cluster_vars)
    if cluster_vars["flux_git_repo_url"].startswith("ssh://"):
        (env / "secrets" / env_schema.DEPLOY_KEY_FILE).write_text(SEALED_PLACEHOLDER, encoding="utf-8")
    return cluster_vars


def _no_match(key: str, value: str) -> str:
    return f"{key}: {no_match(value, _values.schema(_values.CLUSTER_VARS)['properties'][key])}"


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        pytest.param({"backup_path": "srv/backups"}, _no_match("backup_path", "srv/backups"), id="backup-relative"),
        pytest.param({"backup_path": "/srv/../etc"}, _no_match("backup_path", "/srv/../etc"), id="backup-dot-segment"),
        pytest.param({"local_path_data": "/var/lib/jarvis/../etc"}, _no_match("local_path_data", "/var/lib/jarvis/../etc"),
                     id="data-dot-segment"),
        pytest.param({"dns_suffix": "lan"}, _no_match("dns_suffix", "lan"), id="dns-suffix-one-label"),
        pytest.param({"dns_suffix": "home.local"}, _no_match("dns_suffix", "home.local"), id="dns-suffix-local"),
        pytest.param({"core_git_repo_url": "https://github.com/example-owner/example-core/"},
                     _no_match("core_git_repo_url", "https://github.com/example-owner/example-core/"), id="core-url-trailing-slash"),
        pytest.param({"k3s_kubelet_eviction_hard": "memory.available<500mb"}, _no_match("k3s_kubelet_eviction_hard", "memory.available<500mb"),
                     id="eviction-not-a-quantity"),
        pytest.param({"k3s_kubelet_eviction_hard": "nodefs.available<10%,memory.available<"},
                     _no_match("k3s_kubelet_eviction_hard", "nodefs.available<10%,memory.available<"), id="eviction-without-a-threshold"),
        pytest.param({"flux_git_repo_url": "git@github.com:me/lab.git"}, "flux_git_repo_url: 'git@github.com:me/lab.git' is not valid under any of"
                     f" the given schemas. {_values.schema(_values.CLUSTER_VARS)['properties']['flux_git_repo_url']['description']}", id="root-url-scp-form"),
        pytest.param({"time_zone": "Etc/UTC"}, "(top level): Additional properties are not allowed ('time_zone' was unexpected)", id="time-zone-gone"),
        pytest.param({"jarvis_env": "env-other"}, "jarvis_env must match the env directory name (env-test)",
                     id="jarvis-env-not-the-folder"),
        pytest.param({"pod_cidr": "not-a-pod-cidr"}, "pod_cidr must be a CIDR", id="pod-cidr-not-a-cidr"),
        pytest.param({"service_cidr": "not-a-service-cidr"}, "service_cidr must be a CIDR", id="service-cidr-not-a-cidr"),
        pytest.param({"flux_git_repo_url": LAN_ROOT, "flux_known_hosts": DEFAULTS["flux_known_hosts"]}, NO_LAN_KEY,
                     id="known-hosts-root-host-missing"),
        pytest.param({"flux_git_repo_url": LAN_ROOT}, NO_LAN_KEY, id="known-hosts-unset-off-github"),
    ],
)  # fmt: skip
def test_each_cluster_vars_rule_refuses_its_value(tmp_path: Path, change: dict, problem: str) -> None:
    """A cluster-vars rule passes its bad value, or refuses it with another rule's message."""
    _env_with(tmp_path, change)
    assert _problems(tmp_path) == [f"{CLUSTER_VARS}: {problem}"]


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"ssh_user": None}, id="ssh-user-omitted"),
        # Only a zone under .local is refused, not a label that starts with local.
        pytest.param({"dns_suffix": "home.localdomain"}, id="dns-suffix-localdomain"),
        pytest.param({"flux_git_repo_url": LAN_ROOT, "flux_known_hosts": "git.example.lan ssh-ed25519 AAAAC3Nza="},
                     id="known-hosts-own-forge"),
        pytest.param({"flux_git_repo_url": "ssh://git@github.com/o/r",
                      "flux_known_hosts": DEFAULTS["flux_known_hosts"] + "\ngitlab.com ssh-ed25519 AAAAC3NzaB"},
                     id="known-hosts-several-lines"),
        pytest.param({"flux_git_repo_url": "ssh://git@github.com/o/r"}, id="known-hosts-unset-on-github"),
        pytest.param({"flux_git_try_ref": "refs/heads/try"}, id="on-a-work-branch"),
    ],
)  # fmt: skip
def test_cluster_vars_resolve_with_the_schema_defaults(tmp_path: Path, change: dict) -> None:
    """An env that leaves out optional keys fails, or validation fills in a default for a key the schema gives none."""
    cluster_vars = _env_with(tmp_path, change)
    resolved = validate_env_tree(tmp_path)
    assert resolved == {"env-test": {**DEFAULTS, **cluster_vars}}
    assert not set(OPTIONAL_KEYS) & (resolved["env-test"].keys() - cluster_vars.keys())


# The largest reserve, in percent of 16 GiB, under which each threshold still stands.
@pytest.mark.parametrize(
    ("threshold", "percent"),
    [("500Mi", 3), ("1.5Gi", 9), (".5Gi", 3), ("2e+9", 11), ("1600000Ki", 9), ("2G", 11), ("2e9", 11), ("2000M", 11), ("2000000k", 11), ("2000000000", 11), ("12.5%", 12)],
)
def test_site_reads_every_threshold_validate_passes(monkeypatch: pytest.MonkeyPatch, threshold: str, percent: int) -> None:
    """jarvis node apply stops on an eviction threshold jarvis validate passes, or reads it as another size beside the node's reserve."""
    monkeypatch.syspath_prepend(REPO_ROOT / "infra" / "ansible" / "roles" / "k3s" / "filter_plugins")
    reserve = importlib.import_module("memory_reserve").with_memory_reserve
    for text in (f"memory.available<{threshold}", f"nodefs.available<10%, memory.available < {threshold},"):
        assert _values.cluster_var_ok("k3s_kubelet_eviction_hard", text)
        kept = [entry.strip() for entry in text.split(",") if entry]
        assert reserve(text, 16384, percent) == ",".join(kept)
        assert reserve(text, 16384, percent + 1) == ",".join([*kept[:-1], f"memory.available<{percent + 1}%"])


@pytest.mark.parametrize(
    ("service_cidr", "features", "problems"),
    [
        pytest.param("10.43.0.0/23", [], [], id="off-any-range"),
        pytest.param("10.43.0.0/22", ["app-dns"], [], id="on-22"),
        pytest.param("10.43.0.0/23", ["app-dns"], [
            f"{CLUSTER_VARS}: service_cidr 10.43.0.0/23 is smaller than /22: App DNS takes its address 10.43.0.53, which must sit"
            " in Kubernetes' static ClusterIP band"], id="on-23"),
    ],
)  # fmt: skip
def test_app_dns_needs_a_service_range_that_holds_its_address(tmp_path: Path, service_cidr: str, features: list[str],
                                                                problems: list[str]) -> None:
    """With App DNS listed, a service_cidr smaller than /22 passes, leaving its 53rd address outside the static ClusterIP band; with it off, a range fails."""
    env = _write_env(tmp_path, cluster_vars={**_valid_cluster_vars(), "service_cidr": service_cidr})
    set_switches(env, features=features)
    assert _problems(tmp_path) == problems


@pytest.mark.parametrize(
    ("text", "features", "problems"),
    [
        pytest.param("alerts_provider: discord\n", ["alerts"], [], id="listed-sound"),
        pytest.param("[]\n", ["alerts"], ["envs/env-test/values/alerts.yaml: (top level): [] is not of type 'object'"],
                     id="listed-a-list"),
        pytest.param("provider: discord\n", ["alerts"], ["envs/env-test/values/alerts.yaml: (top level): Additional properties"
                     " are not allowed ('provider' was unexpected)"], id="listed-unknown-key"),
        pytest.param("provider: discord\n", [], [], id="unlisted-unread"),
    ],
)  # fmt: skip
def test_a_feature_settings_file_is_held_to_its_schema_while_listed(tmp_path: Path, text: str, features: list[str],
                                                                     problems: list[str]) -> None:
    """A listed feature's settings file escapes its schema, or an unlisted feature's file is read."""
    env = _write_env(tmp_path)
    set_switches(env, features=features)
    (env / "secrets" / "alerts-notify.sops.yaml").write_text(SEALED_PLACEHOLDER, encoding="utf-8")
    (env / "values" / "alerts.yaml").write_text(text, encoding="utf-8")
    assert _problems(tmp_path) == problems


@pytest.mark.parametrize(
    ("hosts", "problem"),
    [
        pytest.param("{node.example: {node_roles: [control_plane, backup]}}", "expected at least one edge host", id="no-edge"),
        pytest.param("{node.example: {node_roles: [backup, edge]}}", "expected exactly one control_plane host, found 0",
                     id="no-control-plane"),
        pytest.param("{a.example: {node_roles: [control_plane, backup, edge]}, b.example: {node_roles: [control_plane]}}",
                     "expected exactly one control_plane host, found 2", id="two-control-planes"),
        pytest.param("{node.example: {node_roles: [control_plane, edge]}}", "expected exactly one backup host, found 0",
                     id="no-backup"),
        pytest.param("{a.example: {node_roles: [control_plane, backup, edge]}, b.example: {node_roles: [backup]}}",
                     "expected exactly one backup host, found 2", id="two-backups"),
    ],
)  # fmt: skip
def test_host_roles_are_held_across_hosts(tmp_path: Path, hosts: str, problem: str) -> None:
    """Across hosts, exactly one control_plane and one backup host, and at least one edge host."""
    _write_env(tmp_path, hosts_yml=f"all: {{hosts: {hosts}}}\n")
    assert _problems(tmp_path) == [f"envs/env-test/inventory/hosts.yml: {problem}"]


_HOST_KEYS = "A host takes core's keys, and Ansible's own ansible_* settings but a password, which would be pushed in the clear."


@pytest.mark.parametrize(
    ("settings", "refused"),
    [
        pytest.param({"ansible_port": 2222, "ansible_ssh_private_key_file": "~/.ssh/lab"}, None, id="ansibles-own"),
        pytest.param({"k3s_kubelet_kube_reservd": "cpu=1"}, "k3s_kubelet_kube_reservd", id="a-core-key-mistyped"),
        pytest.param({"ansible_become_password": "hunter2"}, "ansible_become_password", id="a-password"),
        pytest.param({"ansible_ssh_pass": "hunter2"}, "ansible_ssh_pass", id="a-login-password"),
    ],
)
def test_a_host_takes_ansibles_own_settings_and_no_other_key(tmp_path: Path, settings: dict, refused: str | None) -> None:
    """The inventory refuses ansible_port, takes a mistyped key of core's or a password in the clear, or prints that password."""
    hosts = {"all": {"hosts": {"node.example": {"node_roles": ["control_plane", "backup", "edge"], **settings}}}}
    _write_env(tmp_path, hosts_yml=yaml.safe_dump(hosts))
    assert _problems(tmp_path) == ([] if refused is None else [
        f"envs/env-test/inventory/hosts.yml: all.hosts.node.example: '{refused}' does not match any of the regexes: '^ansible_(?!.*pass)'. {_HOST_KEYS}"])


def test_a_hosts_own_eviction_hard_is_held_to_the_envs_rule(tmp_path: Path) -> None:
    """A host's eviction-hard passes validate in a form the env's may not have, and stops jarvis node apply."""
    host = "{node_roles: [control_plane, backup, edge], k3s_kubelet_eviction_hard: 'memory.available<100MB'}"
    _write_env(tmp_path, hosts_yml=f"all: {{hosts: {{node.example: {host}}}}}\n")
    assert _problems(tmp_path) == ["envs/env-test/inventory/hosts.yml: all.hosts.node.example."
                                   + _no_match("k3s_kubelet_eviction_hard", "memory.available<100MB")]


@pytest.mark.parametrize(
    ("change", "features", "rel", "message"),
    [
        *(pytest.param({}, [], rel, f"env-test: missing required file envs/env-test/{rel}", id=Path(rel).name.split(".")[0])
          for rel in ("values/cluster-vars.yaml", "inventory/hosts.yml", "values/switches.yaml")),
        *(pytest.param({}, [], rel, f"env-test: missing required file envs/env-test/{rel}; jarvis secrets mint --env env-test mints it",
                       id=Path(rel).name.split(".")[0])
          for rel in ("secrets/k3s-token.sops.yaml", "secrets/cert-manager-ca.sops.yaml", "secrets/backups-restic.sops.yaml")),
        pytest.param({"flux_git_repo_url": "ssh://git@github.com/example-owner/example-cluster"}, [],
                     "secrets/flux-deploy-key.sops.yaml",
                     "env-test: missing required file envs/env-test/secrets/flux-deploy-key.sops.yaml;"
                     " jarvis secrets rotate deploy-key --env env-test makes one", id="ssh-root-deploy-key"),
        *(pytest.param({}, [feature], f"secrets/{file}",
                       f"env-test: values/switches.yaml lists {feature}, missing required file envs/env-test/secrets/{file};"
                       f" seal it with jarvis secrets encrypt --env env-test --name {file.removesuffix('.sops.yaml')} <manifest>",
                       id=feature)
          for feature, row in ROWS.items() for file in row.sealed),
    ],
)  # fmt: skip
def test_an_env_holds_each_file_something_reads(tmp_path: Path, change: dict, features: list[str], rel: str, message: str) -> None:
    """An env missing a file something reads (values, init's secrets, a deploy key, a listed feature's sealed file) passes, or fails without that file's message."""
    env = _write_env(tmp_path, cluster_vars={**_valid_cluster_vars(), **change})
    set_switches(env, features=features)
    path = env / rel
    held = path.read_text(encoding="utf-8") if path.is_file() else SEALED_PLACEHOLDER
    path.unlink(missing_ok=True)
    assert _problems(tmp_path) == [message]
    path.write_text(held, encoding="utf-8")
    assert _problems(tmp_path) == []


@pytest.mark.parametrize("rel", ["secrets/grafana-admin.sops.yaml", "secrets/hermes/token.sops.yaml"], ids=["top-level", "in-a-folder"])
def test_a_sealed_file_nothing_reads_warns(tmp_path: Path, capsys: pytest.CaptureFixture[str], rel: str) -> None:
    """A sealed file under an env's secrets/ that nothing reads fails the env or goes unsaid, or one that something reads warns."""
    env = _write_env(tmp_path)
    (env / rel).parent.mkdir(exist_ok=True)
    (env / rel).write_text(SEALED_PLACEHOLDER, encoding="utf-8")
    runtime.warn.cache_clear()
    capsys.readouterr()
    assert _problems(tmp_path) == []
    assert capsys.readouterr().err == (f"WARN env-schema: envs/env-test/{rel}: nothing reads it, as no rendered Kustomization lists it; run jarvis"
                                       " render --env env-test, then delete it if nothing reads it still, or turn on what uses it\n")


@pytest.mark.parametrize("rel", ["alerts-notify.yaml", "app-notes/token.yml", ".k3s-token.sops.yaml.swp"], ids=["unsealed", "in-a-folder", "an-editors"])
def test_secrets_holds_sealed_files_alone(tmp_path: Path, rel: str) -> None:
    """A file under an env's secrets/ that isn't a sealed *.sops.yaml passes, so a plaintext Secret is pushed; or notes elsewhere in the env fail."""
    env = _write_env(tmp_path)
    (env / "NOTES.md").write_text("mine\n", encoding="utf-8")
    assert _problems(tmp_path) == []
    (env / "secrets" / rel).parent.mkdir(exist_ok=True)
    (env / "secrets" / rel).write_text("kind: Secret\n", encoding="utf-8")
    assert _problems(tmp_path) == [f"env-test: envs/env-test/secrets/{rel} is not a sealed *.sops.yaml, and a secret can't be taken back once it is"
                                   " pushed: move it out of secrets/, and if it is a secret, seal it with jarvis secrets encrypt --env env-test"
                                   " --name <name> <manifest>"]


@pytest.mark.parametrize("features", [["alerts"], []], ids=["alerts-on", "alerts-off"])
def test_a_values_file_nothing_reads_warns_once(tmp_path: Path, capsys: pytest.CaptureFixture[str], features: list[str]) -> None:
    """A mistyped values file goes unsaid or fails the env, or a feature's own file warns, though it stays in Git while the feature is off."""
    env = _write_env(tmp_path)
    set_switches(env, features=features)
    (env / "secrets" / "alerts-notify.sops.yaml").write_text(SEALED_PLACEHOLDER, encoding="utf-8")
    for name in ("alerts.yaml", "alert.yaml"):
        (env / "values" / name).write_text("{}\n", encoding="utf-8")
    runtime.warn.cache_clear()
    capsys.readouterr()
    assert (_problems(tmp_path), _problems(tmp_path, "env-test")) == ([], [])
    assert capsys.readouterr().err == "WARN env-schema: envs/env-test/values/alert.yaml: neither core nor any feature reads it\n"


def test_a_feature_keeps_its_sealed_file_while_off(tmp_path: Path) -> None:
    """A feature's sealed file fails while the env doesn't list the feature, so switching it off means deleting a seal."""
    env = _write_env(tmp_path)
    for row in ROWS.values():
        for file in row.sealed:
            (env / "secrets" / file).write_text(SEALED_PLACEHOLDER, encoding="utf-8")
    assert _problems(tmp_path) == []


def test_every_sealed_file_opens_for_exactly_the_env_recipients(tmp_path: Path) -> None:
    """A sealed file not SOPS-encrypted to exactly the env's creation-rule recipients passes, or fails without naming jarvis secrets mint --update-recipients."""
    token = copy_sample(tmp_path) / "envs" / "env-00" / "secrets" / "k3s-token.sops.yaml"
    assert _problems(tmp_path, "env-00") == []
    doc = yaml.safe_load(token.read_text(encoding="utf-8"))
    token.write_text("stringData:\n  server_token: plain\n", encoding="utf-8")
    assert _problems(tmp_path, "env-00") == [
        "envs/env-00/secrets/k3s-token.sops.yaml: not SOPS-encrypted with age; seal it with jarvis secrets encrypt"]
    doc["sops"]["age"] = doc["sops"]["age"][:1] + [{"recipient": FIXTURE_RECIPIENT, "enc": "x"}]
    token.write_text(yaml.safe_dump(doc), encoding="utf-8")
    assert _problems(tmp_path, "env-00") == [
        "envs/env-00/secrets/k3s-token.sops.yaml: encrypted to 2 age recipient(s) that are not the 1 in .sops.yaml's rule"
        " for envs/env-00/secrets/; run jarvis secrets mint --env env-00 --update-recipients"]


@pytest.mark.parametrize(
    ("sops_yaml", "message"),
    [
        pytest.param({"creation_rules": []}, "expected exactly one creation rule for envs/env-test/secrets/, found 0", id="no-rule"),
        pytest.param({"creation_rules": [RULE, RULE]}, "expected exactly one creation rule for envs/env-test/secrets/, found 2",
                     id="two-rules"),
        pytest.param({"creation_rules": [{**RULE, "path_regex": "^envs/(env-test|env-x)/secrets/"}]},
                     "expected exactly one creation rule for envs/env-test/secrets/, found 0", id="rule-edited-by-hand"),
        pytest.param({"creation_rules": [EVERY_FILE, RULE]}, f"creation rule '.*' {TAKES.format('app-notes/token.sops.yaml')}",
                     id="every-files-rule-first"),
        pytest.param({"creation_rules": [NO_REGEX, RULE]}, f"creation rule '' {TAKES.format('app-notes/token.sops.yaml')}",
                     id="a-rule-with-no-regex-first"),
        # sops looks for a match anywhere in the path.
        pytest.param({"creation_rules": [{**EVERY_FILE, "path_regex": "\\.sops\\.yaml$"}, RULE]},
                     f"creation rule '\\\\.sops\\\\.yaml$' {TAKES.format('app-notes/token.sops.yaml')}", id="a-rule-for-every-sealed-file-first"),
        pytest.param({"creation_rules": [{**EVERY_FILE, "path_regex": "app-notes/"}, RULE]},
                     f"creation rule 'app-notes/' {TAKES.format('app-notes/token.sops.yaml')}", id="a-rule-for-one-app-first"),
        pytest.param("{\n", "invalid YAML: " + yaml_error("{\n"), id="invalid-yaml"),
    ],
)  # fmt: skip
def test_sops_yaml_seals_each_envs_files_by_its_one_rule(tmp_path: Path, sops_yaml: dict | str, message: str) -> None:
    """A .sops.yaml with an env's rule missing, edited or twice, or another's above it that sops takes its files by, passes validate_env_tree or validate_one_env."""
    app = _write_env(tmp_path) / "secrets" / "app-notes"
    app.mkdir()
    (app / "token.sops.yaml").write_text(SEALED_PLACEHOLDER, encoding="utf-8")
    text = sops_yaml if isinstance(sops_yaml, str) else yaml.safe_dump(sops_yaml, sort_keys=False)
    (tmp_path / ".sops.yaml").write_text(text, encoding="utf-8")
    assert _problems(tmp_path) == _problems(tmp_path, "env-test") == [f".sops.yaml: {message}"]


@pytest.mark.parametrize("rules", [
    pytest.param([RULE, EVERY_FILE], id="every-files-rule-last"),
    pytest.param([ELSEWHERE, RULE, age.creation_rule("env-gone", [FIXTURE_RECIPIENT])], id="rules-for-other-files"),
    # Go's own syntax, which Python's re refuses.
    pytest.param([{"path_regex": "^\\pL+$", "age": FIXTURE_RECIPIENT}, RULE], id="a-regex-python-cannot-read"),
])
def test_an_operators_own_creation_rules_pass(tmp_path: Path, rules: list[dict]) -> None:
    """validate refuses a rule in .sops.yaml that takes no env's files, or stops on one it can't read."""
    _write_env(tmp_path)
    (tmp_path / ".sops.yaml").write_text(yaml.safe_dump({"creation_rules": rules}, sort_keys=False), encoding="utf-8")
    assert _problems(tmp_path) == _problems(tmp_path, "env-test") == []


def test_an_envs_rule_encrypts_only_to_cores_kind_of_key(tmp_path: Path) -> None:
    """An env's rule with a recipient other than an X25519 age key passes, though jarvis secrets rotate age cannot read it."""
    _write_env(tmp_path)
    quantum = f"age1pq1{'q' * 1900}"
    for sealed in (tmp_path / "envs" / "env-test" / "secrets").glob("*.sops.yaml"):
        doc = yaml.safe_load(sealed.read_text(encoding="utf-8"))
        doc["sops"]["age"].append({"recipient": quantum, "enc": "x"})
        sealed.write_text(yaml.safe_dump(doc), encoding="utf-8")
    rule = {**RULE, "age": f"{FIXTURE_RECIPIENT},{quantum}"}
    (tmp_path / ".sops.yaml").write_text(yaml.safe_dump({"creation_rules": [rule]}, sort_keys=False), encoding="utf-8")
    assert _problems(tmp_path) == _problems(tmp_path, "env-test") == [
        ".sops.yaml: the rule for envs/env-test/secrets/ encrypts to age1pq1qqqqqqqqq..., not an X25519 age public key"
        " (age1...), the kind core reads; age-keygen -pq=false makes one"]


def test_envs_limits_the_env_checks_to_the_named_envs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """ENVS doesn't limit validate_env_tree to the named envs, or hides other env folders from .sops.yaml's rules."""
    _write_env(tmp_path, "env-test")
    (_write_env(tmp_path, "env-broken") / "values" / "cluster-vars.yaml").write_text("not: valid\n", encoding="utf-8")
    broken = _values.problems(_values.CLUSTER_VARS, {"not": "valid"}, "envs/env-broken/values/cluster-vars.yaml")
    assert _problems(tmp_path) == broken != []
    monkeypatch.setenv(env_schema.ENVS_VAR, "env-broken")
    assert _problems(tmp_path) == broken
    monkeypatch.setenv(env_schema.ENVS_VAR, "env-test")
    assert set(validate_env_tree(tmp_path)) == {"env-test"}


@pytest.mark.parametrize(
    ("module", "argv", "prog", "missing"),
    [
        pytest.param(mint, [], "jarvis secrets mint", "--env", id="secrets"),
        pytest.param(encrypt, ["--name", "example"], "jarvis secrets encrypt", "--env", id="encrypt"),
        pytest.param(encrypt, ["--env", "env-test"], "jarvis secrets encrypt", "--name", id="encrypt-without-name"),
        pytest.param(render, [], "jarvis render", "--env", id="render"),
        pytest.param(check, [], "jarvis app check", "folder", id="app-check"),
    ],
)
def test_cli_requires_env(module, argv: list[str], prog: str, missing: str, monkeypatch, capsys: pytest.CaptureFixture[str]) -> None:
    """jarvis secrets mint (jarvis/secrets/mint.py), jarvis secrets encrypt (jarvis/secrets/encrypt.py) or jarvis render runs without --env, or encrypt without --name; or one of them, or jarvis app check, does nothing as a module."""
    monkeypatch.setattr(sys, "argv", [module.__file__, *argv])
    with pytest.raises(SystemExit) as exited:
        runpy.run_path(module.__file__, run_name="__main__")
    out, err = capsys.readouterr()
    assert (exited.value.code, out, err.splitlines()[-1]) == (2, "", f"{prog}: error: the following arguments are required: {missing}")


def _run_site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *args: str, main=site.main, exits: int = 0, lists: int = 0) -> tuple[int, list[str]]:
    """Run jarvis node apply (or main, as jarvis node update) on tmp_path/instance's env-00 with a stub ansible-playbook that exits so, and lists when asked for its hosts; return its exit code and the stub's argv, extra-vars as @vars."""
    log = tmp_path / "ap.log"
    log.unlink(missing_ok=True)
    stub = tmp_path / "bin" / "ansible-playbook"
    stub.parent.mkdir(exist_ok=True)
    stub.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\" > \"${CALL_LOG}\"\n"
                    "for a; do case \"$a\" in @*) cp \"${a#@}\" \"${CALL_LOG}.vars\";; esac; done\n"
                    f"[ \"$a\" = --list-hosts ] && exit {lists}\nexit {exits}\n")
    stub.chmod(0o755)
    monkeypatch.setenv("CALL_LOG", str(log))
    monkeypatch.setenv("PATH", f"{stub.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("INSTANCE", str(tmp_path / "instance"))
    code = main(["--env", "env-00", *args])
    return code, ["@vars" if arg.startswith("@") else arg for arg in log.read_text().splitlines()] if log.exists() else []


def test_site_passes_inventories_tags_limit_and_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """jarvis node apply runs the playbook on other inventories, without the env's values and each known feature's host step in one extra-vars file, or --check without --diff."""
    root = copy_sample(tmp_path / "instance")
    command = ["site.yml", "-i", f"{root}/envs/env-00/inventory/hosts.yml", "-i", "../inventory/roles", "-e", "@vars"]
    assert _run_site(tmp_path, monkeypatch) == (0, command)
    cluster_vars = yaml.safe_load((root / "envs/env-00/values/cluster-vars.yaml").read_text(encoding="utf-8"))
    app_dns, gpu = ({"path": str(folder(name) / "host.yml"), "listed": False} for name in ("app-dns", "gpu"))
    assert json.loads((tmp_path / "ap.log.vars").read_text(encoding="utf-8")) == {
        **DEFAULTS, **cluster_vars, "jarvis_instance_root": str(root),
        "controller_kubeconfig_path": str(Path.home() / ".kube" / "jarvis-env-00.yaml"),
        "sops_age_key_file": str(age.key_path(cluster_vars["age_key_file"])),
        "sops_age_recipients": [age.public_key(root / ".age" / "keys.txt")], "jarvis_feature_hosts": [app_dns, gpu],
    }  # fmt: skip
    flags = ["--tags", "base-os,k3s", "--limit", "cp-1", "--check"]
    assert _run_site(tmp_path, monkeypatch, *flags) == (0, [*command, *flags, "--diff"])
    set_switches(root / "envs/env-00", features=["app-dns"])
    assert _run_site(tmp_path, monkeypatch) == (0, command)
    assert json.loads((tmp_path / "ap.log.vars").read_text(encoding="utf-8"))["jarvis_feature_hosts"] == [{**app_dns, "listed": True}, gpu]


@pytest.mark.parametrize(
    ("ansible", "code"),
    [
        pytest.param(ExitCode.GENERIC_ERROR, 1, id="ansible-error"),
        pytest.param(ExitCode.HOST_FAILED, 1, id="host-failed"),
        pytest.param(ExitCode.HOST_UNREACHABLE, 4, id="host-unreachable"),
        pytest.param(ExitCode.INVALID_CLI_OPTION, 4, id="ansible-setting-invalid"),
        pytest.param(ExitCode.KEYBOARD_INTERRUPT, 130, id="ctrl-c"),
        pytest.param(ExitCode.UNKNOWN_ERROR, 1, id="ansible-crashed"),
    ],
)
def test_a_playbooks_exit_code_becomes_jarviss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ansible: int, code: int) -> None:
    """jarvis node apply or node update exits with one of Ansible's own codes, or with a jarvis code that means something else."""
    copy_sample(tmp_path / "instance")
    assert [_run_site(tmp_path, monkeypatch, main=main, exits=ansible)[0] for main in (site.main, site.update_main)] == [code, code]


@pytest.mark.parametrize(("lists", "code"), [pytest.param(1, 2, id="no-host-to-list"), pytest.param(0, 1, id="another-error")])
def test_a_limit_that_leaves_no_host_is_a_usage_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lists: int, code: int) -> None:
    """jarvis node apply or node update gives a --limit that leaves no host a failed run's code, or another error of Ansible's a usage error's."""
    copy_sample(tmp_path / "instance")
    assert [_run_site(tmp_path, monkeypatch, "--limit", "node9", main=main, exits=ExitCode.GENERIC_ERROR, lists=lists)[0]
            for main in (site.main, site.update_main)] == [code, code]


def _invalid(root: Path, name: str) -> dict:
    raise ValidationError(["envs/env-00: broken"])


def test_site_refuses_an_invalid_env_before_ansible(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """The env schema runs first; an invalid env runs no playbook and exits 3."""
    monkeypatch.setattr(site, "validate_one_env", _invalid)
    assert _run_site(tmp_path, monkeypatch) == (3, [])
    assert capsys.readouterr().out == "REFUSE node apply: env-00 fails validation\nenvs/env-00: broken\n"


def test_node_update_runs_update_yml_as_site_runs_site_yml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """jarvis node update runs update.yml other than as site runs site.yml, or skips the env schema refusal."""
    root = copy_sample(tmp_path / "instance")
    _run_site(tmp_path, monkeypatch)
    site_vars = (tmp_path / "ap.log.vars").read_text(encoding="utf-8")
    command = ["update.yml", "-i", f"{root}/envs/env-00/inventory/hosts.yml", "-i", "../inventory/roles", "-e", "@vars"]
    flags = ["--limit", "cp-1", "--check"]
    assert _run_site(tmp_path, monkeypatch, *flags, main=site.update_main) == (0, [*command, *flags, "--diff"])
    assert (tmp_path / "ap.log.vars").read_text(encoding="utf-8") == site_vars
    monkeypatch.setattr(site, "validate_one_env", _invalid)
    assert _run_site(tmp_path, monkeypatch, main=site.update_main) == (3, [])
    assert capsys.readouterr().out == "REFUSE node update: env-00 fails validation\nenvs/env-00: broken\n"
