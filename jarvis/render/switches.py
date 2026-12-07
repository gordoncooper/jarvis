"""Render an env's Flux wiring from values/switches.yaml (schema/CONTRACT.md).

Writes flux/kustomization.yaml, flux/kustomizations/features.yaml (the features stage, with the
values it substitutes), flux/platform-configs/kustomization.yaml and
flux/features/kustomization.yaml, with what each listed feature's render hook adds (app hosting:
the app wiring and its credentials' registrations). Names and each listed feature's settings and
rules are checked before the first write; env-schema then checks what needs the whole env, such
as sealed files. A second run changes nothing.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from jarvis import features as _features
from jarvis.env import switches as _switches
from jarvis.schema.env import feature_problems, switches_problems


def refusals(env_dir: Path, repo_root: Path) -> list[str]:
    """What the env's values give that the render refuses: its switches, then each listed feature's
    settings and rules (an app's, read at its pinned tag). Run on the env's own folder, so each names
    a file its owner can open."""
    if not (env_dir / _switches.SWITCHES_FILE).is_file():
        return [f"{env_dir.relative_to(repo_root)}: missing {_switches.SWITCHES_FILE}"]
    cluster_vars = yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8")) or {}
    return switches_problems(env_dir, repo_root) or feature_problems(env_dir, cluster_vars)


def render_env(env_dir: Path, repo_root: Path) -> None:
    """Write the env's Flux wiring, once refusals has passed."""
    data, _ = _switches.load(env_dir)
    cluster_vars = yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8")) or {}
    added = _features.rendered(env_dir, _switches.listed(env_dir), cluster_vars)
    for rel, text in {
        **added.files,
        _switches.SYNC_REL: _switches.sync(cluster_vars, env_dir.name),
        _switches.ROOT_REL: _switches.root_kustomization(added.root),
        _switches.FEATURES_STAGE_REL: _switches.features_stage(env_dir.name, added.substitute),
        _switches.PLATFORM_CONFIGS_REL: _switches.platform_configs(data, extra_components=added.platform),
        _switches.FEATURES_REL: _switches.features(data, extra_components=added.features),
    }.items():
        (env_dir / "flux" / rel).parent.mkdir(parents=True, exist_ok=True)
        (env_dir / "flux" / rel).write_text(text, encoding="utf-8")
