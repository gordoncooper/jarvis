"""Render envs/<env>/flux/generated/apps.yaml from values/apps.yaml (core/feature/app-hosting/CONTRACT.md).

jarvis/render/switches.py runs this with the rest of the env's wiring, once its refusals (env-schema's
apps_problems among them) have passed. Each app is read at its pinned tag, and each chart app's
chart for its release. With no app listed there is nothing to render, and it removes the file
and its line in flux/kustomization.yaml.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from jarvis import features as _features
from jarvis.apps import checkout as _checkout
from jarvis.apps import values as _apps
from jarvis.env import switches as _switches
from jarvis.schema.env import resolve_cluster_vars


def render_env(env_dir: Path) -> str | None:
    """The rendered file, or None when the env lists no app."""
    cluster_vars = yaml.safe_load((env_dir / "values" / "cluster-vars.yaml").read_text(encoding="utf-8")) or {}
    data, _ = _apps.load_values(env_dir)
    if not _apps.app_names(data):
        return None
    settings = _features.settings(env_dir, _switches.APP_HOSTING)[0]
    return _apps.render(data, resolve_cluster_vars(cluster_vars), settings, _checkout.apps_repo_root(env_dir))
