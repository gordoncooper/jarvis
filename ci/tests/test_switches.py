"""An env's switches file: names render the Flux wiring, and an unknown name or stale wiring fails."""

from __future__ import annotations

import ast
import dataclasses
import graphlib
import shutil
from pathlib import Path

import pytest
import yaml

from jarvis import features as _features
from jarvis.env import switches as _switches
from jarvis.env.runtime import Refused
from jarvis.render.env import render_env
from jarvis.schema import values as _values
from jarvis.schema.env import ValidationError, validate_one_env
from support import (
    REPO_ROOT,
    ExampleCopy,
    _kustomize_build,
    copy_sample,
    core_at,
    flux_built,
    git,
    render_switches,
    set_switches,
    yaml_error,
)

_MALFORMED = "alerts_provider: [discord\n"


def _copy(tmp_path: Path, *features: str) -> ExampleCopy:
    """A copy of the sample env-00 with features on (none: core only), at tmp_path."""
    return ExampleCopy(copy_sample(tmp_path, *features), "env-00")


def _tree(copy: ExampleCopy) -> dict[str, str]:
    """Every file under the env's values and flux trees, by path."""
    return {
        path.relative_to(copy.env_dir).as_posix(): path.read_text(encoding="utf-8")
        for top in ("values", "flux")
        for path in (copy.env_dir / top).rglob("*")
        if path.is_file()
    }


def _objects(copy: ExampleCopy, rel: str) -> set[tuple[str, str]]:
    return {(doc["kind"], doc["metadata"]["name"]) for doc in flux_built(copy.root, copy.name, rel)}


def _edit(env_dir: Path, values: str, change: dict | str) -> None:
    """values/<values>.yaml with change made as an owner edits it: None removes a key, a mapping changes the mapping it meets, a str is the whole text."""
    path = env_dir / "values" / f"{values}.yaml"
    if isinstance(change, str):
        path.write_text(change, encoding="utf-8")
        return
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    for key, value in change.items():
        data[key] = {k: v for k, v in {**data[key], **value}.items() if v is not None} if isinstance(value, dict) else value
    path.write_text(yaml.safe_dump({key: value for key, value in data.items() if value is not None}, sort_keys=False), encoding="utf-8")


def test_a_listed_app_takes_its_name_and_its_pin(tmp_path: Path) -> None:
    """Listing an app in values/apps.yaml changes more than that file and its wiring, or a second render changes something."""
    copy = _copy(tmp_path, "app-hosting")
    _edit(copy.env_dir, "apps", {"apps": {"hello-web": None}})
    render_switches(copy.env_dir, copy.root)
    validate_one_env(copy.root, copy.name)
    before = _tree(copy)
    assert "app-hello-web-wiring" not in before["flux/generated/apps.yaml"]

    _edit(copy.env_dir, "apps", {"apps": {"hello-web": {"version": "v0.4.0"}}})
    render_switches(copy.env_dir, copy.root)
    after = _tree(copy)
    assert "app-hello-web-wiring" in after["flux/generated/apps.yaml"]
    assert "refs/tags/hello-web/v0.4.0" in after["flux/generated/apps.yaml"]
    assert {path for path in after if after[path] != before.get(path)} == {
        "values/apps.yaml", "flux/generated/apps.yaml", "flux/apps/hello-web/kustomization.yaml", "flux/apps/hello-web/network.yaml",
        "flux/apps/hello-web/resources.yaml"}
    validate_one_env(copy.root, copy.name)
    render_switches(copy.env_dir, copy.root)
    assert _tree(copy) == after


@pytest.mark.parametrize(
    ("features", "values", "change", "problem"),
    [
        pytest.param(("app-hosting",), "switches", {"features": ["app-hosting", "observability"]},
                     "features: unknown name 'observability' (known: alerts, app-dns, app-hosting, cluster-read, gpu, offsite-backup-copy)",
                     id="unknown-feature"),
        pytest.param((), "switches", {"apps": ["notes"]}, "(top level): Additional properties are not allowed ('apps' was unexpected)",
                     id="apps-listed"),
        pytest.param(("app-hosting",), "apps", {"apps": {"hello-web": {"version": "v0.3.0", "grants": ["trust"]}}},
                     "apps.hello-web.grants.0: 'trust' is not one of ['privileged', 'root', 'host-network', 'host-path', 'internet',"
                     " 'lan-all']", id="unknown-grant"),
        pytest.param(("alerts",), "alerts", _MALFORMED, f"invalid YAML: {yaml_error(_MALFORMED)}", id="malformed-settings"),
        pytest.param(("alerts",), "alerts", "provider: discord\n",
                     "(top level): Additional properties are not allowed ('provider' was unexpected)", id="unknown-settings-key"),
    ],
)  # fmt: skip
def test_an_unknown_name_fails_and_refuses_the_render(tmp_path: Path, features: tuple, values: str, change: dict | str,
                                                      problem: str) -> None:
    """validate or the render takes an unknown feature, an app name in the switches, settings a feature's schema refuses or an unknown grant, or the render writes before refusing."""
    copy = _copy(tmp_path, *features)
    _edit(copy.env_dir, values, change)
    message = f"envs/{copy.name}/values/{values}.yaml: {problem}"
    with pytest.raises(ValidationError) as caught:
        validate_one_env(copy.root, copy.name)
    before = _tree(copy)
    with pytest.raises(Refused) as refused:
        render_switches(copy.env_dir, copy.root)
    assert (caught.value.messages, str(refused.value), _tree(copy)) == ([message], message, before)


@pytest.mark.parametrize(
    ("name", "kind", "object_name"),
    [
        ("alerts", "Alert", "alerts"),
        ("app-dns", "HelmRelease", "k8s-gateway"),
        ("app-hosting", "CustomResourceDefinition", "apps.hosting.jarvis.io"),
        ("gpu", "HelmRelease", "dra-driver-nvidia-gpu"),
        ("offsite-backup-copy", "CronJob", "restic-offsite"),
    ],
)
def test_a_feature_renders_on_the_features_stage_only_from_its_name(name: str, kind: str, object_name: str) -> None:
    """A feature's folder under core/feature renders in always-on core, or on the features stage (its sealed files, its patches/) before the env names it."""
    folder = f"core/feature/{name}"

    def has_object(rel: str) -> bool:
        return any(isinstance(doc, dict) and (doc["kind"], doc["metadata"]["name"]) == (kind, object_name)
                   for doc in yaml.safe_load_all(_kustomize_build(rel)))

    assert has_object(folder) and not has_object("core/platform/configs")
    on, off = {"features": [name]}, {"features": []}
    sealed = {f"../../secrets/{file}" for file in _features.ROWS[name].sealed}
    assert {line.removeprefix("- ") for line in _switches.features(on).splitlines()} >= {f"../../../../{folder}", *sealed}
    assert folder not in _switches.features(off) and not any(file in _switches.features(off) for file in sealed)
    patches = f"../../../../{folder}/patches"
    assert (patches in _switches.platform_configs(on)) == (REPO_ROOT / folder / "patches").is_dir()
    assert patches not in _switches.platform_configs(off)


def test_the_features_stage_substitutes_only_the_listed_features_values(tmp_path: Path) -> None:
    """The features stage substitutes an unlisted feature's settings (values/alerts.yaml) or App DNS's address, or core's cluster-vars carries either."""
    copy = _copy(tmp_path, "alerts", "app-dns")
    (copy.env_dir / "values" / "alerts.yaml").write_text("alerts_provider: discord\n", encoding="utf-8")
    _edit(copy.env_dir, "cluster-vars", {"service_cidr": "10.96.0.0/12"})
    render_switches(copy.env_dir, copy.root)
    stage = yaml.safe_load((copy.env_dir / "flux" / _switches.FEATURES_STAGE_REL).read_text(encoding="utf-8"))
    built = {(doc["kind"], doc["metadata"]["name"]): doc for doc in flux_built(copy.root, copy.name, "features")}
    configmap = (copy.env_dir / "flux" / "generated" / "cluster-vars-configmap.yaml").read_text(encoding="utf-8")
    assert stage["spec"]["postBuild"]["substitute"] == {"alerts_provider": "discord", "app_dns_cluster_ip": "10.96.0.53"}
    assert built[("Provider", "alerts")]["spec"]["type"] == "discord"
    assert built[("HelmRelease", "k8s-gateway")]["spec"]["values"]["service"]["clusterIP"] == "10.96.0.53"
    assert "alerts_provider" not in configmap and "app_dns_cluster_ip" not in configmap
    set_switches(copy.env_dir, features=[])
    render_switches(copy.env_dir, copy.root)
    stage = yaml.safe_load((copy.env_dir / "flux" / _switches.FEATURES_STAGE_REL).read_text(encoding="utf-8"))
    assert "substitute" not in stage["spec"]["postBuild"]


def test_a_key_the_env_leaves_out_renders_as_its_default_written_out(tmp_path: Path) -> None:
    """validate or the render reads an env's own lines alone, so a key left to core's default is missing, or reads as another value."""
    copy = _copy(tmp_path, *_features.known())
    own = yaml.safe_load((copy.env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8"))
    left_out = {key: value for key, value in _values.defaults(_values.CLUSTER_VARS).items() if key not in own}
    assert {"pod_cidr", "service_cidr", "backup_schedule"} <= set(left_out)

    def rendered(change: dict) -> dict[str, str]:
        _edit(copy.env_dir, "cluster-vars", change)
        render_env(copy.env_dir, copy.root)
        validate_one_env(copy.root, copy.name)
        return {path: text for path, text in _tree(copy).items() if path.startswith("flux/")}

    short = rendered({})
    assert rendered(left_out) == short
    assert rendered({"service_cidr": "10.96.0.0/12"}) != short


def _feature(module: str) -> str | None:
    """The feature whose Python module is, by its folder's name; None for core's."""
    return module.split(".")[2].replace("_", "-") if module.startswith("jarvis.features.") else None


def test_every_feature_hook_resolves_in_its_features_module() -> None:
    """Every hook a feature's row names is a function in jarvis/features/<name>, so a renamed or strayed one fails here, not in an env."""
    hooks = [(name, field.name) for name, row in _features.ROWS.items() for field in dataclasses.fields(row)
             if field.name not in ("sealed", "settings", "publish", "holds", "provides") and getattr(row, field.name)]  # fmt: skip
    assert hooks
    assert [(name, field, at) for name, field in hooks if _feature(at := _features.hook(name, field).__module__) != name] == []


def _imports() -> dict[str, set[str]]:
    """Each jarvis module's imports of other jarvis modules, the ones inside functions too."""
    files = {".".join(path.relative_to(REPO_ROOT).with_suffix("").parts).removesuffix(".__init__"): path
             for path in (REPO_ROOT / "jarvis").rglob("*.py")}  # fmt: skip
    found: dict[str, set[str]] = {name: set() for name in files}
    for name, path in files.items():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found[name] |= {each.name for each in node.names} & files.keys()
            elif isinstance(node, ast.ImportFrom) and node.module in files:
                found[name] |= {full if (full := f"{node.module}.{each.name}") in files else node.module for each in node.names}
    return found


def test_only_a_feature_imports_its_own_modules_and_no_import_goes_round() -> None:
    """Core or another feature imports a feature's module, a module is of no feature core ships, or imports go round, inside functions too."""
    imports = _imports()
    reached = {(name, module) for name, modules in imports.items() for module in modules if _feature(module)}
    assert reached
    assert {(name, module) for name, module in reached if _feature(name) != _feature(module)} == set()
    assert {_feature(name) for name in imports} - {None} <= set(_features.known())
    graphlib.TopologicalSorter(imports).prepare()  # raises CycleError with the round


def test_a_deleted_feature_folder_is_one_unknown_name(tmp_path: Path) -> None:
    """A deleted feature folder that an env still lists gives more than one unknown-name line."""
    copy = _copy(tmp_path / "instance", "app-dns")
    core = tmp_path / "core"
    shutil.copytree(REPO_ROOT / "core", core / "core", ignore=lambda folder, _names: ["app-dns"] if str(folder).endswith("/feature") else [])
    with core_at(core), pytest.raises(ValidationError) as caught:
        validate_one_env(copy.root, copy.name)
    assert caught.value.messages == [
        "envs/env-00/values/switches.yaml: features: unknown name 'app-dns' (known: alerts, app-hosting, cluster-read, gpu, offsite-backup-copy)"]


def test_an_unlisted_feature_is_not_rendered(tmp_path: Path) -> None:
    """A feature is off until named; one name turns it on and brings its objects, on the features stage."""
    copy = _copy(tmp_path, "app-hosting", "offsite-backup-copy")
    assert {("CronJob", "restic-offsite"), ("Deployment", "restic-apps")} <= _objects(copy, "features")
    (copy.env_dir / "values" / "apps.yaml").unlink()
    _edit(copy.env_dir, "switches", {"features": []})
    render_switches(copy.env_dir, copy.root)
    assert _objects(copy, "features") == set()
    assert not any(name.startswith(("app-", "restic-apps", "restic-offsite")) for _kind, name in _objects(copy, "platform-configs"))
    assert not (copy.env_dir / "flux" / "generated" / "apps.yaml").exists()


def test_a_sealed_app_credential_registers_on_the_apps_server(tmp_path: Path) -> None:
    """An app with backups on and a sealed credential doesn't register on the apps server, or one without registers."""
    copy = _copy(tmp_path, "app-hosting")
    validate_one_env(copy.root, copy.name)
    objects = _objects(copy, "features")
    assert {("Deployment", "restic-apps"), ("Secret", "backups-restic-app-notes")} <= objects
    assert not any(name.startswith("backups-restic-app-") and name != "backups-restic-app-notes" for _kind, name in objects)


@pytest.mark.parametrize(
    ("ref", "moved_on", "pinned"),
    [
        pytest.param("refs/tags/v1.0.0", False, True, id="the-tag-the-core-runs"),
        pytest.param("refs/tags/v1.0.0", True, True, id="a-tag-the-core-is-not-at"),
        pytest.param("refs/tags/v2.0.0", False, False, id="a-tag-the-core-lacks"),
        pytest.param("refs/heads/main", False, False, id="a-branch"),
    ],
)
def test_a_tag_pin_renders_the_commit_the_tag_names_in_its_core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ref: str, moved_on: bool,
                                                               pinned: bool) -> None:  # fmt: skip
    """A tag pin's core source pins no commit, or HEAD's, so a moved tag reaches the cluster unrendered, a --core run off the tag fails its render check, or a branch's tip or a missing tag is pinned; or a pinned one, a whole clone, is read as often as a branch's."""
    core = tmp_path / "core"
    core.mkdir()
    for args in (("init", "-q", "-b", "main"), ("commit", "-q", "--allow-empty", "-m", "one"), ("tag", "-a", "v1.0.0", "-m", "v1.0.0")):
        git(core, *args)
    if moved_on:
        git(core, "commit", "-q", "--allow-empty", "-m", "two")
    monkeypatch.setattr(_switches._paths, "core_root", lambda: core)
    cluster_vars = {"flux_git_repo_url": "https://example.com/owner/instance", "flux_git_ref": "refs/heads/main",
                    "core_git_repo_url": "https://example.com/owner/core", "core_git_ref": ref}  # fmt: skip
    source = next(doc for doc in yaml.safe_load_all(_switches.sync(cluster_vars, "env-x")) if doc["metadata"]["name"] == "core")
    commit = {"commit": git(core, "rev-parse", "v1.0.0^{commit}")} if pinned else {}
    pace = {"interval": "24h", "timeout": "10m"} if pinned else {"interval": "1m"}
    assert source["spec"] == {**pace, "url": "https://example.com/owner/core", "ref": {"name": ref, **commit}}
