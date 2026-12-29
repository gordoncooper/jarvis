"""A hosted app's own backup credential (core/feature/app-hosting/CONTRACT.md): registration, render and sealing."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from jarvis.env import runtime, validate
from jarvis.env.runtime import Refused
from jarvis.features.app_hosting import backups
from jarvis.schema.env import ValidationError, validate_one_env
from jarvis.secrets import mint
from jarvis.secrets.sops import encrypt_secret_to_file
from support import copy_sample, flux_built, git, render_switches, sample_root, set_switches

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
    """An app's credential renders somewhere other than the apps server's htpasswd, restic-check and restic-offsite, or replaces core's."""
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
    """An app's credential registers without backups on or without being sealed in its folder, or the backup servers stop rendering."""
    env_dir = copy_sample(tmp_path, *FEATURES) / "envs" / "env-00"
    values = env_dir / "values" / "apps.yaml"
    if not backups:
        values.write_text(values.read_text(encoding="utf-8").replace("  notes:\n", "  notes:\n    backups: false\n"), encoding="utf-8")
    if not sealed:
        # Another secret of the app's is still sealed there.
        credential = env_dir / "secrets" / APP / f"{CREDENTIAL}.sops.yaml"
        credential.rename(credential.with_name("api-key.sops.yaml"))
    render_switches(env_dir, tmp_path)
    docs = _built(tmp_path)
    assert _naming(docs, CREDENTIAL) == set()
    assert {("Deployment", "restic-apps"), ("CronJob", "restic-check"), ("CronJob", "restic-offsite")} <= {
        (doc["kind"], doc["metadata"]["name"]) for doc in docs}


def test_a_dropped_apps_sealed_credential_stays_registered(tmp_path: Path) -> None:
    """Once the env drops an app, the weekly check and the off-host copy lose the credential that opens its backups, or validate asks to delete it."""
    env_dir = copy_sample(tmp_path, *FEATURES) / "envs" / "env-00"
    values = env_dir / "values" / "apps.yaml"
    data = yaml.safe_load(values.read_text(encoding="utf-8"))
    before = _built(tmp_path)
    data["apps"] = {}
    values.write_text(yaml.safe_dump(data), encoding="utf-8")
    render_switches(env_dir, tmp_path)
    docs = _built(tmp_path)
    reads = [("Secret", CREDENTIAL), ("Deployment", "restic-apps"), ("CronJob", "restic-check"), ("CronJob", "restic-offsite")]
    assert _naming(docs, CREDENTIAL) == set(reads)
    assert [_find(docs, *each) for each in reads] == [_find(before, *each) for each in reads]
    validate_one_env(tmp_path, "env-00")


def test_registration_builds_with_the_off_host_copy_off(tmp_path: Path) -> None:
    """A registration fails to build with the off-host copy off."""
    env_dir = copy_sample(tmp_path, *FEATURES) / "envs" / "env-00"
    set_switches(env_dir, features=["app-hosting"])
    render_switches(env_dir, tmp_path)
    assert _naming(_built(tmp_path), CREDENTIAL) == {("Secret", CREDENTIAL), ("Deployment", "restic-apps"), ("CronJob", "restic-check")}


def test_env_schema_rejects_a_credential_outside_its_folder(tmp_path: Path) -> None:
    """An app credential sealed outside its own folder passes env-schema."""
    secrets = copy_sample(tmp_path, *FEATURES) / "envs" / "env-00" / "secrets"
    shutil.move(secrets / APP / f"{CREDENTIAL}.sops.yaml", secrets / f"{CREDENTIAL}.sops.yaml")
    with pytest.raises(ValidationError) as caught:
        validate_one_env(tmp_path, "env-00")
    assert caught.value.messages == [
        "envs/env-00/values/apps.yaml: notes: backups are on and it keeps a backup: true volume, so its credential is"
        " sealed: jarvis secrets mint --env env-00 (or set backups: false)",
        f"envs/env-00/secrets/{CREDENTIAL}.sops.yaml: an app credential is sealed only in its own folder, envs/env-00/secrets/{APP}/",
    ]


_ELSEWHERE = (f"envs/env-00/secrets/{APP}/{CREDENTIAL}.sops.yaml: an app credential's Secret is in namespace platform-backups;"
              " delete the file and seal it again from a manifest that names platform-backups")
_UNREAD = (f"WARN env-schema: envs/env-00/secrets/{APP}/{CREDENTIAL}.sops.yaml: nothing reads it, as no rendered Kustomization lists it;"
           " run jarvis render --env env-00, then delete it if nothing reads it still, or turn on what uses it\n")


@pytest.mark.parametrize(
    ("namespace", "hosting", "message"),
    [
        pytest.param(APP, True, [_ELSEWHERE], id="the-apps"),
        pytest.param(None, True, [_ELSEWHERE], id="none"),
        # Nothing applies it, so it only warns.
        pytest.param(APP, False, _UNREAD, id="hosting-off"),
    ],
)
def test_env_schema_rejects_a_credential_outside_platform_backups(tmp_path: Path, capsys, namespace: str | None, hosting: bool,
                                                                  message: list[str] | str) -> None:
    """An app credential sealed outside platform-backups passes env-schema while app hosting is listed, or goes unsaid while it is off."""
    env_dir = copy_sample(tmp_path, *FEATURES) / "envs" / "env-00"
    sealed = env_dir / "secrets" / APP / f"{CREDENTIAL}.sops.yaml"
    sealed.write_text(sealed.read_text(encoding="utf-8").replace(
        "\n    namespace: platform-backups\n", "\n" if namespace is None else f"\n    namespace: {namespace}\n"), encoding="utf-8")
    if not hosting:
        set_switches(env_dir, features=[feature for feature in FEATURES if feature != "app-hosting"])
        (env_dir / "values" / "apps.yaml").write_text("", encoding="utf-8")
        render_switches(env_dir, tmp_path)
    runtime.warn.cache_clear()
    capsys.readouterr()
    if hosting:
        with pytest.raises(ValidationError) as caught:
            validate_one_env(tmp_path, "env-00")
        assert caught.value.messages == message
    else:
        validate_one_env(tmp_path, "env-00")
        assert capsys.readouterr().err == message


def test_an_apps_sealed_secret_the_render_does_not_list_yet_fails_validate(tmp_path: Path) -> None:
    """validate passes a stale flux/ that leaves an app's new sealed Secret unread, so Flux never applies it."""
    env_dir = copy_sample(tmp_path, *FEATURES) / "envs" / "env-00"
    sealed = (env_dir / "secrets" / APP / f"{CREDENTIAL}.sops.yaml").read_text(encoding="utf-8")
    (env_dir / "secrets" / APP / "keys.sops.yaml").write_text(sealed.replace("namespace: platform-backups", f"namespace: {APP}"), encoding="utf-8")
    assert validate.CHECKS["render"](tmp_path) == [
        "envs/env-00/flux/apps/notes/kustomization.yaml: differs from the render",
        "envs/env-00/flux/generated/apps.yaml: differs from the render", "re-render with jarvis render --env env-00"]
    render_switches(env_dir, tmp_path)
    assert validate.CHECKS["render"](tmp_path) == []


@pytest.mark.parametrize(("namespace", "lines"), [
    pytest.param(APP, [], id="its-own"),
    pytest.param("platform-backups", [f"envs/env-00/secrets/{APP}/keys.sops.yaml: an app's own Secret is in its namespace, {APP}, which its"
                                      f" wiring applies it to as core's account; delete the file and seal it again from a manifest that"
                                      f" names {APP}"], id="core's"),
])
def test_an_apps_own_sealed_secret_stays_in_its_namespace(tmp_path: Path, namespace: str, lines: list[str]) -> None:
    """An app's own sealed Secret in another namespace passes, which its wiring would apply there as core's account."""
    env_dir = copy_sample(tmp_path, *FEATURES) / "envs" / "env-00"
    (env_dir / "secrets" / APP / "keys.sops.yaml").write_text(f"kind: Secret\nmetadata:\n    name: keys\n    namespace: {namespace}\n", encoding="utf-8")
    assert backups.app_credentials(env_dir) == lines


@pytest.fixture
def instance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the sample, as the instance jarvis secrets mint mints into."""
    root = copy_sample(tmp_path, *FEATURES)
    monkeypatch.setattr(mint, "REPO_ROOT", root)
    monkeypatch.setattr(mint, "_repo_root", lambda: root)
    return root


def _tree(root: Path) -> dict[Path, bytes | None]:
    """Every path under root, with each file's bytes."""
    return {path: path.read_bytes() if path.is_file() else None for path in root.rglob("*")}


def test_secrets_writes_nothing_when_a_later_app_is_refused(instance: Path) -> None:
    """jarvis secrets mint seals one app's credential, then stops at the next app's, which git records."""
    env_dir = instance / "envs" / "env-00"
    values, sealed = env_dir / "values" / "apps.yaml", env_dir / "secrets" / APP / f"{CREDENTIAL}.sops.yaml"
    notes = yaml.safe_load(values.read_text(encoding="utf-8"))["apps"]["notes"]
    values.write_text(yaml.safe_dump({"apps": {"another": {**notes, "app": "notes"}, "notes": notes}}, sort_keys=False), encoding="utf-8")
    for args in (("init", "-q"), ("add", "--", str(sealed)), ("commit", "-q", "-m", "sealed")):
        git(instance, *args)
    sealed.unlink()
    before = _tree(instance)
    with pytest.raises(Refused) as refused:
        mint.main(["--env", "env-00"])
    assert str(refused.value).startswith(f"refusing to recreate envs/env-00/secrets/{APP}/{CREDENTIAL}.sops.yaml because git")
    assert _tree(instance) == before
    assert mint.main(["--env", "env-00", "--new-restic-password"]) == 0
    assert sealed.is_file() and (env_dir / "secrets" / "app-another" / "backups-restic-app-another.sops.yaml").is_file()


def test_secrets_checks_the_ca_before_it_seals_an_app_credential(instance: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """jarvis secrets mint seals an app's credential, then refuses the ca.crt it is to restore: the sealed CA holds no certificate."""
    monkeypatch.setenv("SOPS_AGE_KEY_FILE", str(instance / ".age" / "keys.txt"))
    env_dir = instance / "envs" / "env-00"
    encrypt_secret_to_file(repo_root=instance, env="env-00", name="cert-manager-ca", sops_bin="sops",
                           document=mint.secret_doc({"name": "cert-manager-ca"}, {"tls.crt": "not a certificate"}))
    (env_dir / "ca.crt").unlink()
    (env_dir / "secrets" / APP / f"{CREDENTIAL}.sops.yaml").unlink()
    before = _tree(instance)
    with pytest.raises(Refused) as refused:
        mint.main(["--env", "env-00"])
    assert str(refused.value) == "refusing to write a CA root that is not a certificate"
    assert _tree(instance) == before


def test_new_restic_password_reaches_a_listed_apps_recorded_credential(instance: Path) -> None:
    """jarvis secrets mint mints again a listed app's credential git records, unasked or not at all under --new-restic-password."""
    sealed = instance / "envs" / "env-00" / "secrets" / APP / f"{CREDENTIAL}.sops.yaml"
    for args in (("init", "-q"), ("add", "--", str(sealed)), ("commit", "-q", "-m", "sealed")):
        git(instance, *args)
    recorded = sealed.read_bytes()
    sealed.unlink()
    with pytest.raises(Refused):
        mint.main(["--env", "env-00"])
    assert not sealed.exists()
    assert mint.main(["--env", "env-00", "--new-restic-password"]) == 0
    assert sealed.read_bytes() != recorded


@pytest.mark.parametrize("listed", [True, False], ids=["app-hosting-on", "app-hosting-off"])
def test_secrets_mints_app_credentials_only_while_app_hosting_is_listed(instance: Path, listed: bool) -> None:
    env_dir = instance / "envs" / "env-00"
    sealed = env_dir / "secrets" / APP / f"{CREDENTIAL}.sops.yaml"
    sealed.unlink()
    if not listed:
        set_switches(env_dir, features=[feature for feature in FEATURES if feature != "app-hosting"])
    created = mint.bootstrap("env-00", sops_bin=shutil.which("sops"))
    assert (created, sealed.is_file()) == (([str(sealed.relative_to(instance))], True) if listed else ([], False))
