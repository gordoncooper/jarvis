"""A hosted app's own backup credential: registration, render and sealing.

Rules (core/feature/app-hosting/CONTRACT.md): an app credential reaches only the apps server,
restic-check and restic-offsite, and is sealed only in its own namespace's folder. What a login
can open is test_rest_server_isolation.py's; which credential a volume gets is
test_backup_enrollment.py's.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from jarvis.schema.env import ValidationError, validate_one_env
from jarvis.secrets import mint
from support import copy_sample, flux_built, render_switches, sample_root, set_switches

APP = "app-notes"
CREDENTIAL = f"backups-restic-{APP}"
# The apps server comes with app hosting, restic-offsite with the off-host copy.
FEATURES = ("app-hosting", "offsite-backup-copy")


def _find(docs: list[dict], kind: str, name: str) -> dict:
    return next(doc for doc in docs if doc["kind"] == kind and doc["metadata"]["name"] == name)


def _pod(doc: dict) -> dict:
    spec = doc["spec"]
    return (spec["jobTemplate"]["spec"] if doc["kind"] == "CronJob" else spec)["template"]["spec"]


def _built(root: Path) -> list[dict]:
    """What the env's two stages apply: a registration has a half in each."""
    return [doc for stage in ("platform-configs", "features") for doc in flux_built(root, "env-00", stage)]


def _naming(docs: list[dict], text: str) -> set[tuple[str, str]]:
    """(kind, name) of each object that holds text anywhere."""
    return {(doc["kind"], doc["metadata"]["name"]) for doc in docs if text in json.dumps(doc)}


def test_registered_app_renders_its_credential_only_where_needed() -> None:
    """Rule: a registered credential renders sealed, the one secret volume of the apps server (its htpasswd key),
    restic-check and restic-offsite (its password), named nowhere else; core's server keeps its own; the env validates."""
    root = sample_root(*FEATURES)
    docs = _built(root)
    assert _naming(docs, CREDENTIAL) == {("Secret", CREDENTIAL), ("Deployment", "restic-apps"),
                                         ("CronJob", "restic-check"), ("CronJob", "restic-offsite")}  # fmt: skip
    secret = _find(docs, "Secret", CREDENTIAL)
    assert secret["metadata"]["namespace"] == "platform-backups"
    # Sealed: Flux's build masks a SOPS-encrypted Secret's values.
    assert set((secret.get("data") or secret.get("stringData") or {}).values()) == {"**SOPS**"}
    for kind, name, key in (("Deployment", "restic-apps", "htpasswd"), ("CronJob", "restic-check", "RESTIC_PASSWORD"),
                            ("CronJob", "restic-offsite", "RESTIC_PASSWORD")):  # fmt: skip
        pod = _pod(_find(docs, kind, name))
        assert [volume for volume in pod["volumes"] if "secret" in volume] == [
            {"name": APP, "secret": {"secretName": CREDENTIAL, "items": [{"key": key, "path": key}]}}]
        assert {"name": APP, "mountPath": f"/credentials/{APP}", "readOnly": True} in pod["containers"][0]["volumeMounts"]
    core = _pod(_find(docs, "Deployment", "restic"))
    assert {volume["secret"]["secretName"] for volume in core["volumes"] if "secret" in volume} == {"backups-restic"}
    validate_one_env(root, "env-00")


@pytest.mark.parametrize(
    ("backups", "sealed"),
    [pytest.param(False, True, id="backups-off"), pytest.param(True, False, id="credential-not-sealed")],
)
def test_registration_needs_backups_on_and_a_sealed_credential(tmp_path: Path, backups: bool, sealed: bool) -> None:
    """Rule: an app's credential registers only while its backups are on and it is sealed in the app's folder; without
    either, no object names it, and the apps server, restic-check and restic-offsite still render."""
    env_dir = copy_sample(tmp_path, *FEATURES) / "envs" / "env-00"
    values = env_dir / "values" / "apps.yaml"
    if not backups:
        values.write_text(values.read_text(encoding="utf-8").replace("  notes:\n", "  notes:\n    backups: false\n"), encoding="utf-8")
    if not sealed:
        shutil.rmtree(env_dir / "secrets" / APP)
    render_switches(env_dir, tmp_path)
    docs = _built(tmp_path)
    assert _naming(docs, CREDENTIAL) == set()
    assert {("Deployment", "restic-apps"), ("CronJob", "restic-check"), ("CronJob", "restic-offsite")} <= {
        (doc["kind"], doc["metadata"]["name"]) for doc in docs}


def test_registration_builds_with_the_off_host_copy_off(tmp_path: Path) -> None:
    """Rule: with the off-host copy off, a registration's half on the features stage still builds: its restic-offsite
    patch matches nothing and is skipped, and the credential reaches the apps server and restic-check alone."""
    env_dir = copy_sample(tmp_path, *FEATURES) / "envs" / "env-00"
    set_switches(env_dir, features=["app-hosting"])
    render_switches(env_dir, tmp_path)
    assert _naming(_built(tmp_path), CREDENTIAL) == {("Secret", CREDENTIAL), ("Deployment", "restic-apps"), ("CronJob", "restic-check")}


def test_env_schema_rejects_a_credential_outside_its_folder(tmp_path: Path) -> None:
    """Rule: an app credential sealed outside its own folder fails env-schema, which names the file and its folder; the
    app then has no credential where it must be. A hand-edited registration is the render check's (test_render.py)."""
    secrets = copy_sample(tmp_path, *FEATURES) / "envs" / "env-00" / "secrets"
    shutil.move(secrets / APP / f"{CREDENTIAL}.sops.yaml", secrets / f"{CREDENTIAL}.sops.yaml")
    with pytest.raises(ValidationError) as caught:
        validate_one_env(tmp_path, "env-00")
    assert caught.value.messages == [
        "envs/env-00/values/apps.yaml: notes: backups are on and it keeps a backup: true volume, so its credential is"
        " sealed: jarvis secrets --env env-00 (or set backups: false)",
        f"envs/env-00/secrets/{CREDENTIAL}.sops.yaml: an app credential is sealed only in its own folder, envs/env-00/secrets/{APP}/",
    ]


_ELSEWHERE = (f"envs/env-00/secrets/{APP}/{CREDENTIAL}.sops.yaml: an app credential's Secret is in namespace platform-backups;"
              " delete the file and seal it again from a manifest that names platform-backups")
_UNREAD = (f"env-00: envs/env-00/secrets/{APP}/{CREDENTIAL}.sops.yaml is sealed but nothing reads it: no rendered Kustomization"
           " lists it; run jarvis render --env env-00, then delete it if it is still unread, or enable what uses it")


@pytest.mark.parametrize(
    ("namespace", "hosting", "message"),
    [
        pytest.param(APP, True, _ELSEWHERE, id="the-apps"),
        pytest.param(None, True, _ELSEWHERE, id="none"),
        pytest.param(APP, False, _UNREAD, id="hosting-off"),
    ],
)
def test_env_schema_rejects_a_credential_outside_platform_backups(tmp_path: Path, namespace: str | None, hosting: bool,
                                                                  message: str) -> None:
    """Rule: while app hosting is listed, an app credential's Secret is in platform-backups, where the apps server,
    restic-check and restic-offsite read it; one sealed with another namespace or none fails env-schema, which names the
    file. Off, its secrets hook does not run, and the file is one nothing reads."""
    env_dir = copy_sample(tmp_path, *FEATURES) / "envs" / "env-00"
    sealed = env_dir / "secrets" / APP / f"{CREDENTIAL}.sops.yaml"
    sealed.write_text(sealed.read_text(encoding="utf-8").replace(
        "\n    namespace: platform-backups\n", "\n" if namespace is None else f"\n    namespace: {namespace}\n"), encoding="utf-8")
    if not hosting:
        set_switches(env_dir, features=[feature for feature in FEATURES if feature != "app-hosting"])
        (env_dir / "values" / "apps.yaml").write_text("", encoding="utf-8")
        render_switches(env_dir, tmp_path)
    with pytest.raises(ValidationError) as caught:
        validate_one_env(tmp_path, "env-00")
    assert caught.value.messages == [message]


@pytest.fixture
def instance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the sample, as the instance jarvis secrets mints into."""
    root = copy_sample(tmp_path, *FEATURES)
    monkeypatch.setattr(mint, "REPO_ROOT", root)
    monkeypatch.setattr(mint, "_repo_root", lambda: root)
    return root


def _tree(root: Path) -> dict[Path, bytes | None]:
    """Every path under root, with each file's bytes."""
    return {path: path.read_bytes() if path.is_file() else None for path in root.rglob("*")}


def test_bootstrap_app_mints_an_app_credential_once(instance: Path) -> None:
    """Rule: bootstrap_app mints a missing app credential in its app's folder; a second run changes nothing."""
    sealed = instance / "envs" / "env-00" / "secrets" / APP / f"{CREDENTIAL}.sops.yaml"
    sealed.unlink()
    assert mint.bootstrap_app("env-00", APP, sops_bin=shutil.which("sops")) == [str(sealed.relative_to(instance))]
    before = _tree(instance)
    assert mint.bootstrap_app("env-00", APP, sops_bin=shutil.which("sops")) == []
    assert _tree(instance) == before


@pytest.mark.parametrize("listed", [True, False], ids=["app-hosting-on", "app-hosting-off"])
def test_secrets_mints_app_credentials_only_while_app_hosting_is_listed(instance: Path, listed: bool) -> None:
    """Rule: jarvis secrets runs app hosting's secrets hook only while the env lists it: on, it mints an app's missing
    credential; off, it mints none."""
    env_dir = instance / "envs" / "env-00"
    sealed = env_dir / "secrets" / APP / f"{CREDENTIAL}.sops.yaml"
    sealed.unlink()
    if not listed:
        set_switches(env_dir, features=[feature for feature in FEATURES if feature != "app-hosting"])
    created = mint.bootstrap("env-00", sops_bin=shutil.which("sops"))
    assert (created, sealed.is_file()) == (([str(sealed.relative_to(instance))], True) if listed else ([], False))
