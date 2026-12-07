"""An env's switches file: names render the Flux wiring, and an unknown name or stale wiring fails."""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import pytest
import yaml

from jarvis import features as _features
from jarvis.env import switches as _switches
from jarvis.schema.env import ValidationError, validate_one_env
from support import (
    REPO_ROOT,
    ExampleCopy,
    _kustomize_build,
    copy_sample,
    core_at,
    flux_built,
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


def _merged(data: dict, change: dict) -> dict:
    merged = dict(data)
    for key, value in change.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = _merged(merged[key], value) if isinstance(value, dict) and isinstance(merged.get(key), dict) else value
    return merged


def _edit(env_dir: Path, values: str, change: dict | str) -> None:
    """values/<values>.yaml with change made, as an owner edits it: None removes a key, and a mapping changes the
    mapping it meets. A str is the file's whole text."""
    path = env_dir / "values" / f"{values}.yaml"
    if isinstance(change, str):
        path.write_text(change, encoding="utf-8")
        return
    data = _merged(yaml.safe_load(path.read_text(encoding="utf-8")) or {}, change)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def test_a_listed_app_takes_its_name_and_its_pin(tmp_path: Path) -> None:
    """Rule: an app's entry in values/apps.yaml, its name and pinned version, enables it: only that
    file and its wiring change, and a second render changes nothing."""
    copy = _copy(tmp_path, "app-hosting")
    _edit(copy.env_dir, "apps", {"apps": {"hello-web": None}})
    render_switches(copy.env_dir, copy.root)
    validate_one_env(copy.root, copy.name)
    before = _tree(copy)
    assert "app-hello-web-wiring" not in before["flux/generated/apps.yaml"]

    _edit(copy.env_dir, "apps", {"apps": {"hello-web": {"version": "v0.3.0"}}})
    render_switches(copy.env_dir, copy.root)
    after = _tree(copy)
    assert "app-hello-web-wiring" in after["flux/generated/apps.yaml"]
    assert "refs/tags/hello-web/v0.3.0" in after["flux/generated/apps.yaml"]
    assert {path for path in after if after[path] != before.get(path)} == {"values/apps.yaml", "flux/generated/apps.yaml"}
    validate_one_env(copy.root, copy.name)
    render_switches(copy.env_dir, copy.root)
    assert _tree(copy) == after


@pytest.mark.parametrize(
    ("features", "values", "change", "problem"),
    [
        pytest.param(("app-hosting",), "switches", {"features": ["app-hosting", "observability"]},
                     "features: unknown name 'observability' (known: alerts, app-dns, app-hosting, offsite-backup-copy)",
                     id="unknown-feature"),
        pytest.param((), "switches", {"apps": ["notes"]}, "(top level): Additional properties are not allowed ('apps' was unexpected)",
                     id="apps-listed"),
        pytest.param(("app-hosting",), "apps", {"apps": {"hello-web": {"version": "v0.3.0", "grants": ["trust"]}}},
                     "hello-web: grants: trust: unknown grant (known: privileged, root, host-network, host-path, lan-all,"
                     " hostname <value>, lan-port <value>, lan-target <value>)", id="unknown-grant"),
        pytest.param(("alerts",), "alerts", _MALFORMED, f"invalid YAML: {yaml_error(_MALFORMED)}", id="malformed-settings"),
        pytest.param(("alerts",), "alerts", "provider: discord\n",
                     "(top level): Additional properties are not allowed ('provider' was unexpected)", id="unknown-settings-key"),
    ],
)  # fmt: skip
def test_an_unknown_name_fails_and_refuses_the_render(tmp_path: Path, features: tuple, values: str, change: dict | str,
                                                      problem: str) -> None:
    """Rule: validate refuses a feature core does not hold, app names in the switches (the apps an env runs are
    values/apps.yaml's entries only), a listed feature's settings its schema refuses and an unknown grant; the render
    refuses each with that message before it writes."""
    copy = _copy(tmp_path, *features)
    _edit(copy.env_dir, values, change)
    message = f"envs/{copy.name}/values/{values}.yaml: {problem}"
    with pytest.raises(ValidationError) as caught:
        validate_one_env(copy.root, copy.name)
    before = _tree(copy)
    with pytest.raises(SystemExit) as refused:
        render_switches(copy.env_dir, copy.root)
    assert (caught.value.messages, refused.value.code, _tree(copy)) == ([message], message, before)


@pytest.mark.parametrize(
    ("name", "kind", "object_name"),
    [
        ("alerts", "Alert", "alerts"),
        ("app-dns", "HelmRelease", "k8s-gateway"),
        ("app-hosting", "CustomResourceDefinition", "apps.hosting.jarvis.io"),
        ("offsite-backup-copy", "CronJob", "restic-offsite"),
    ],
)
def test_a_feature_renders_on_the_features_stage_only_from_its_name(name: str, kind: str, object_name: str) -> None:
    """Rule: always-on core carries no feature. A feature's folder sits under core/feature, the always-on list does not
    build it, and the env's features stage lists it, its sealed files and, on platform-configs, its patches/ only
    once the env names it."""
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
    """Rule: the features stage substitutes each listed feature's published settings (values/alerts.yaml) and App DNS's
    address, service_cidr's 53rd; with neither listed it substitutes nothing, and core's cluster-vars carries neither."""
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


def test_app_dns_with_no_service_range_leaves_it_to_validate(tmp_path: Path) -> None:
    """Rule: with App DNS listed and service_cidr unset, the render has no address to give App DNS and writes the rest,
    and validate says the key is required, rather than the render failing on a missing key."""
    copy = _copy(tmp_path, "app-dns")
    _edit(copy.env_dir, "cluster-vars", {"service_cidr": None})
    render_switches(copy.env_dir, copy.root)
    with pytest.raises(ValidationError) as caught:
        validate_one_env(copy.root, copy.name)
    assert caught.value.messages == [f"envs/{copy.name}/values/cluster-vars.yaml: (top level): 'service_cidr' is a required property"]


def test_every_feature_hook_resolves() -> None:
    """Rule: every hook a feature's row names resolves to a function, so a renamed one fails here, not in an env."""
    hooks = [(name, field.name) for name, row in _features.ROWS.items() for field in dataclasses.fields(row)
             if field.name not in ("sealed", "settings", "publish", "holds") and getattr(row, field.name)]  # fmt: skip
    assert hooks and all(callable(_features.hook(name, field)) for name, field in hooks)


def test_a_deleted_feature_folder_is_one_unknown_name(tmp_path: Path) -> None:
    """Rule: the features core knows are its feature folders: with one deleted, an env that lists it gets one line,
    the name unknown, and the rest of core's checks name nothing of it."""
    copy = _copy(tmp_path / "instance", "app-dns")
    core = tmp_path / "core"
    shutil.copytree(REPO_ROOT / "core", core / "core", ignore=lambda folder, _names: ["app-dns"] if folder.endswith("/feature") else [])
    with core_at(core), pytest.raises(ValidationError) as caught:
        validate_one_env(copy.root, copy.name)
    assert caught.value.messages == [
        "envs/env-00/values/switches.yaml: features: unknown name 'app-dns' (known: alerts, app-hosting, offsite-backup-copy)"]


def test_an_unlisted_feature_is_not_rendered(tmp_path: Path) -> None:
    """Rule: a feature is off until named; one name turns it on and brings its objects, on the features stage."""
    copy = _copy(tmp_path, "app-hosting", "offsite-backup-copy")
    assert {("CronJob", "restic-offsite"), ("Deployment", "restic-apps")} <= _objects(copy, "features")
    (copy.env_dir / "values" / "apps.yaml").unlink()
    _edit(copy.env_dir, "switches", {"features": []})
    render_switches(copy.env_dir, copy.root)
    assert _objects(copy, "features") == set()
    assert not any(name.startswith(("app-", "restic-apps", "restic-offsite")) for _kind, name in _objects(copy, "platform-configs"))
    assert not (copy.env_dir / "flux" / "generated" / "apps.yaml").exists()


def test_a_sealed_app_credential_registers_on_the_apps_server(tmp_path: Path) -> None:
    """Rule: app-hosting brings the apps server, and each app with backups on and a sealed credential registers on it
    (notes, whose volume jarvis secrets minted one for); an app without one registers nothing."""
    copy = _copy(tmp_path, "app-hosting")
    validate_one_env(copy.root, copy.name)
    objects = _objects(copy, "features")
    assert {("Deployment", "restic-apps"), ("Secret", "backups-restic-app-notes")} <= objects
    assert not any(name.startswith("backups-restic-app-") and name != "backups-restic-app-notes" for _kind, name in objects)
