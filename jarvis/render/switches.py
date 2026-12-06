"""Render an env's Flux wiring from values/switches.yaml (schema/CONTRACT.md).

Writes flux/kustomization.yaml, flux/kustomizations/features.yaml (the features stage, with the
values it substitutes), flux/platform-configs/kustomization.yaml and
flux/features/kustomization.yaml, each with its half of a registration under backups/ for each app
with backups on whose credential is sealed, and flux/generated/apps.yaml from values/apps.yaml.
Names, each listed feature's settings and grants are checked before the first write; env-schema then
checks what needs the whole env, such as sealed files. A second run changes nothing.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from jarvis import features as _features
from jarvis.apps import backups as _app_backups
from jarvis.apps import values as _apps
from jarvis.env import switches as _switches
from jarvis.render import apps as render_apps
from jarvis.schema.env import apps_problems, feature_problems, switches_problems


def refusals(env_dir: Path, repo_root: Path) -> list[str]:
    """What the env's values give that the render refuses: its switches, then each listed feature's
    settings and rules, then its apps, each read at its pinned tag. Run on the env's own folder, so
    each names a file its owner can open."""
    if not (env_dir / _switches.SWITCHES_FILE).is_file():
        return [f"{env_dir.relative_to(repo_root)}: missing {_switches.SWITCHES_FILE}"]
    cluster_vars = yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8")) or {}
    return (switches_problems(env_dir, repo_root) or feature_problems(env_dir, cluster_vars)
            or apps_problems(env_dir, repo_root, cluster_vars))


def render_env(env_dir: Path, repo_root: Path) -> None:
    """Write the env's Flux wiring, once refusals has passed."""
    apps = render_apps.render_env(env_dir)
    data, _ = _switches.load(env_dir)
    flux = env_dir / "flux"
    app_data, _ = _apps.load_values(env_dir)
    registrations = _app_backups.write_registrations(env_dir, _app_backups.registered(env_dir, app_data))
    cluster_vars = yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8")) or {}
    substitute = _features.substitute(env_dir, _switches.listed(env_dir), cluster_vars)
    for rel, text in (
        (_switches.SYNC_REL, _switches.sync(cluster_vars, env_dir.name)),
        (_switches.ROOT_REL, _switches.root_kustomization(apps_generated=_apps.GENERATED_REL if apps else None)),
        (_switches.FEATURES_STAGE_REL, _switches.features_stage(env_dir.name, substitute)),
        (_switches.PLATFORM_CONFIGS_REL, _switches.platform_configs(data, extra_components=registrations)),
        (_switches.FEATURES_REL, _switches.features(data, extra_components=registrations)),
    ):
        (flux / rel).parent.mkdir(parents=True, exist_ok=True)
        (flux / rel).write_text(text, encoding="utf-8")
    generated = flux / _apps.GENERATED_REL
    if apps is None:
        generated.unlink(missing_ok=True)
    else:
        generated.parent.mkdir(parents=True, exist_ok=True)
        generated.write_text(apps, encoding="utf-8")
