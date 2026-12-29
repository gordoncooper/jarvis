"""The jarvis-apps apps (a snapshot in fixtures/app-hosting/jarvis-apps: the examples env-00 lists, and gpu-demo) against jarvis app check, the env's wiring, env-schema and admission."""

from __future__ import annotations

from pathlib import Path

import pytest
import sample
import yaml

from jarvis.features.app_hosting import problems as _problems
from jarvis.features.app_hosting import render as _render
from jarvis.features.app_hosting import values as _apps
from jarvis.features.app_hosting.app_file import chart_objects, check_folder
from jarvis.schema.env import read_cluster_vars
from support import (
    FILE_FAILS,
    NO_HOST,
    PASS,
    REPO_ROOT,
    app_deploy,
    app_doc,
    app_mutated,
    copy_sample,
    run_admission,
    sample_root,
)

EXAMPLES = REPO_ROOT / "ci" / "tests" / "fixtures" / "app-hosting" / "jarvis-apps"
APPS = ["hello-web", "notes", "lan-demo"]


def _write(env_dir: Path, apps: dict) -> None:
    """The env's apps.yaml with apps as its apps."""
    path = env_dir / _apps.APPS_VALUES
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text(encoding="utf-8")), "apps": apps}, sort_keys=False), encoding="utf-8")


def _env(tmp_path: Path) -> tuple[Path, Path, dict]:
    """An instance holding env-00, with lan-demo's grant, its wiring re-rendered."""
    instance = tmp_path / "instance"
    env_dir = copy_sample(instance, "app-hosting") / "envs" / "env-00"
    values: dict[str, dict] = {app: {"version": sample.example_pins()[app]} for app in APPS}
    values["lan-demo"]["grants"] = ["lan-port http 18080"]
    _write(env_dir, values)
    (env_dir / "flux" / _render.GENERATED_REL).write_text(_render.rendered(env_dir, read_cluster_vars(env_dir)).files[_render.GENERATED_REL], encoding="utf-8")
    return instance, env_dir, values


def _chart(app: str) -> dict:
    """An example's chart, empty when it ships deploy/ manifests."""
    return yaml.safe_load((EXAMPLES / app / "app.yaml").read_text(encoding="utf-8"))["spec"].get("chart", {})


def _objects(app: str) -> list[dict]:
    """An example's objects as the cluster gets them: deploy/'s, or its chart's."""
    if not _chart(app):
        return app_deploy(EXAMPLES, app)
    docs, error = chart_objects(app, _chart(app))
    assert error is None, error
    return docs


def _admission_env(values: dict) -> dict[str, tuple[dict, list[str]]]:
    """The examples as the admission kit's env: each App, with the grants values give it."""
    return {app: (app_doc(EXAMPLES, app), _apps.grants_for(values, app)) for app in APPS}


@pytest.mark.parametrize("app", [*APPS, "gpu-demo"])
def test_app_check_passes_each_example(app: str) -> None:
    """Each app file, gpu-demo's still at v1alpha1 among them, and its objects pass app-check."""
    assert check_folder(EXAMPLES / app) == []


def test_committed_env_00_render_wires_the_examples_and_passes_env_schema() -> None:
    """env-00's committed render is the examples' wiring, and env-schema passes it."""
    env_dir = sample_root("app-hosting") / "envs" / "env-00"
    docs = yaml.safe_load_all((env_dir / "flux" / _render.GENERATED_REL).read_text(encoding="utf-8"))
    subs = {d["spec"]["postBuild"]["substitute"]["app_name"]: d["spec"]["postBuild"]["substitute"] for d in docs if d and d["kind"] == "Kustomization"}
    assert list(subs) == APPS
    cluster_vars = read_cluster_vars(env_dir)
    assert _problems.apps_problems(env_dir, cluster_vars) == []


def test_examples_pass_admission_with_the_env_line(tmp_path: Path) -> None:
    """An example app is refused with env-00's grant once app-priority sets its class."""
    _instance, _env_dir, values = _env(tmp_path)
    env = _admission_env(values)
    docs = [doc for app in APPS for doc in _objects(app)]
    run_admission(tmp_path, env, "granted", None, [(doc, PASS) for doc in app_mutated(env, docs)])


def test_gpu_demo_passes_admission_once_core_makes_its_claim(tmp_path: Path) -> None:
    """gpu-demo is refused with the grant gpu once app-priority and app-gpu have run, or admitted as it ships."""
    env = {"gpu-demo": (app_doc(EXAMPLES, "gpu-demo"), ["gpu"])}
    docs = app_deploy(EXAMPLES, "gpu-demo")
    claimed = app_mutated(env, docs)
    assert [doc["spec"]["template"]["spec"]["resourceClaims"] for doc in claimed] == [
        [{"name": "gpu", "resourceClaimTemplateName": "env-gpu"}]] * 2
    for doc in docs:
        doc["metadata"]["name"] += "-as-shipped"
    run_admission(tmp_path, env, "gpu-demo", None, [*((doc, PASS) for doc in claimed), *((doc, FILE_FAILS) for doc in docs)])


@pytest.mark.parametrize(("chart_values", "refusal"), [
    pytest.param({"defaultPodOptions": {"hostNetwork": True}}, "grant: host network and host ports need the app file's risky.hostNetwork",
                 id="host-network"),
    pytest.param({"controllers": {"lan-demo": {"containers": {"whoami": {"probes": {"readiness": {"spec": {"httpGet": {"host": "10.0.0.1"}}}}}}}}},
                 NO_HOST, id="probe-host"),
])
def test_env_values_for_a_chart_are_held_to_the_app_rules(tmp_path: Path, chart_values: dict, refusal: str) -> None:
    """Env values for a chart that ask for the host's network, or give a probe a host, pass env-schema."""
    _instance, env_dir, values = _env(tmp_path)
    values["lan-demo"]["values"] = chart_values
    _write(env_dir, values)
    cluster_vars = read_cluster_vars(env_dir)
    problems = _problems.apps_problems(env_dir, cluster_vars)
    where = f"envs/env-00/{_apps.APPS_VALUES}: lan-demo {values['lan-demo']['version']}: lan-demo chart {_chart('lan-demo')['version']}"
    assert problems == [f"{where}: app-file: app-lan-demo/Deployment/lan-demo: {refusal}"]
