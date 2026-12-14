"""The jarvis-apps examples env-00 lists (a snapshot in fixtures/app-hosting/jarvis-apps) against jarvis/apps/check.py, the env's wiring, env-schema and admission."""

from __future__ import annotations

from pathlib import Path

import pytest
import sample
import yaml

from jarvis.apps import values as _apps
from jarvis.apps.app_file import chart_objects, check_folder
from jarvis.checks.flux_build import env_tree
from jarvis.schema import env as env_schema
from support import PASS, REPO_ROOT, app_deploy, app_doc, app_mutated, copy_sample, run_admission, sample_root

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
    values = {app: {"version": sample.example_pins()[app]} for app in APPS}
    values["lan-demo"]["grants"] = ["lan-port http 18080"]
    _write(env_dir, values)
    cluster_vars = yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8"))
    for rel, text in _apps.rendered(env_dir, cluster_vars).files.items():
        (env_dir / "flux" / rel).parent.mkdir(parents=True, exist_ok=True)
        (env_dir / "flux" / rel).write_text(text, encoding="utf-8")
    return instance, env_dir, values


def _chart(app: str) -> dict | None:
    return yaml.safe_load((EXAMPLES / app / "app.yaml").read_text(encoding="utf-8"))["spec"].get("chart")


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


@pytest.mark.parametrize("app", APPS)
def test_app_check_passes_each_example(app: str) -> None:
    """Each example app file and its objects pass app-check."""
    assert check_folder(EXAMPLES / app) == []


def test_committed_env_00_render_wires_the_examples_and_passes_env_schema() -> None:
    """env-00's committed render is the examples' wiring, and env-schema passes it."""
    env_dir = sample_root("app-hosting") / "envs" / "env-00"
    docs = yaml.safe_load_all((env_dir / "flux" / _apps.GENERATED_REL).read_text(encoding="utf-8"))
    subs = {d["spec"]["postBuild"]["substitute"]["app_name"]: d["spec"]["postBuild"]["substitute"] for d in docs if d and d["kind"] == "Kustomization"}
    assert list(subs) == APPS
    cluster_vars = yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8"))
    assert env_schema.apps_problems(env_dir, cluster_vars) == []


def test_examples_pass_admission_with_the_env_line(tmp_path: Path) -> None:
    """An example app is refused with env-00's grant once app-priority sets its class."""
    _instance, _env_dir, values = _env(tmp_path)
    env = _admission_env(values)
    docs = [doc for app in APPS for doc in _objects(app)]
    run_admission(tmp_path, env, "granted", None, [(doc, PASS) for doc in app_mutated(env, docs)])


def test_env_values_for_a_chart_are_held_to_the_app_rules(tmp_path: Path) -> None:
    """Env values for a chart that ask for the host's network pass env-schema."""
    _instance, env_dir, values = _env(tmp_path)
    values["lan-demo"]["values"] = {"defaultPodOptions": {"hostNetwork": True}}
    _write(env_dir, values)
    cluster_vars = yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8"))
    problems = env_schema.apps_problems(env_dir, cluster_vars)
    where = f"envs/env-00/{_apps.APPS_VALUES}: lan-demo {values['lan-demo']['version']}: lan-demo chart {_chart('lan-demo')['version']}"
    assert problems == [f"{where}: app-file: app-lan-demo/Deployment/lan-demo: grant: host network and host ports need the app file's risky.hostNetwork"]


def test_a_chart_apps_release_is_applied_by_its_wiring_after_the_features_stage(tmp_path: Path) -> None:
    """A chart app's source, values or release is applied by the root, so a core move can upgrade it before app-tenant and the grant policies."""
    instance, _env_dir, _values = _env(tmp_path)
    tree = env_tree(instance, "envs/env-00/flux")
    assert tree.error is None

    def chart(docs: list[dict]) -> list[str]:
        return sorted(f"{doc['kind']}/{doc['metadata']['name']}" for doc in docs
                      if doc["kind"] in ("OCIRepository", "ConfigMap", "HelmRelease") and doc["metadata"]["name"].startswith("app-lan-demo"))  # fmt: skip

    wiring = next(path for path in tree.paths if path.kustomization["metadata"]["name"] == "app-lan-demo-wiring")
    assert (chart(tree.env_docs), chart(wiring.docs)) == ([], ["ConfigMap/app-lan-demo-values", "HelmRelease/app-lan-demo", "OCIRepository/app-lan-demo"])
    root = sorted(doc["metadata"]["name"] for doc in tree.env_docs if doc["kind"] == "Kustomization" and doc["metadata"]["name"].startswith("app-"))
    assert (root, wiring.kustomization["spec"]["dependsOn"]) == (["app-hello-web-wiring", "app-lan-demo-wiring", "app-notes-wiring"],
                                                                [{"name": "features"}])  # fmt: skip
