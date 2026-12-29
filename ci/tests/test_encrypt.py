"""jarvis secrets encrypt: where it seals each Secret, and what it refuses before sops runs."""

from __future__ import annotations

import functools
import io
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import require_cli

import support
from jarvis.env.runtime import Misused, Refused
from jarvis.features.app_hosting import backups
from jarvis.secrets import encrypt
from jarvis.secrets.sops import SopsError

CREDENTIAL = "backups-restic-app-demo"
NO_MAPPING = "the manifest's metadata, and any annotations in it, are mappings"
SEGMENTS = "an env, a namespace and a name hold only [a-z0-9-]"
NAMESPACE = "{} holds a Secret in namespace platform-backups; to seal it in app-demo, delete the file and seal it again"
NOT_A_SECRET = "stdin must be a Kubernetes Secret manifest (kind: Secret)"


def _doc(name: str | None, namespace: str | None = "demo", token: str = "PLAINTEXT-MARKER") -> dict:
    metadata = {"annotations": {"kustomize.toolkit.fluxcd.io/prune": "disabled"}}
    metadata |= {key: value for key, value in (("name", name), ("namespace", namespace)) if value is not None}
    return {"apiVersion": "v1", "kind": "Secret", "metadata": metadata, "type": "Opaque", "stringData": {"token": token}}


def _sealed(name: str | None, namespace: str | None = "demo", token: str = "PLAINTEXT-MARKER") -> dict:
    """The Secret as jarvis secrets encrypt seals it: Flux substitutes nothing in it, since it decrypts first."""
    doc = _doc(name, namespace, token)
    doc["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/substitute"] = "disabled"
    return doc


def _secret(name: str | None, namespace: str | None = "demo", token: str = "PLAINTEXT-MARKER") -> str:
    return yaml.safe_dump(_doc(name, namespace, token), sort_keys=False)


def _paths(root: Path) -> set[str]:
    """Every file and folder under root (a symlink is listed, not followed)."""
    return {path.relative_to(root).as_posix() for path in root.rglob("*")}


def _opened(root: Path, rel: str) -> dict:
    """The sealed file at rel, decrypted with the instance's throwaway key."""
    env = {**os.environ, "SOPS_AGE_KEY_FILE": str(root / ".age" / "keys.txt")}
    return yaml.safe_load(subprocess.run(["sops", "decrypt", rel], cwd=root, env=env, capture_output=True, text=True,
                                         check=True).stdout)  # fmt: skip


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The instance at tmp_path, env-test sealed to a throwaway key, with SOPS_AGE_KEY_FILE unset: a seal needs no key."""
    require_cli("sops")
    support.sealing_root(tmp_path, monkeypatch)
    (tmp_path / "envs" / "env-test").mkdir(parents=True)
    monkeypatch.delenv("SOPS_AGE_KEY_FILE", raising=False)
    return tmp_path.resolve()


@pytest.mark.parametrize(
    ("argv", "rel", "given", "sealed"),
    [
        pytest.param(["--name", "sample-secret"], "envs/env-test/secrets/sample-secret.sops.yaml",
                     ("sample-secret", "demo"), ("sample-secret", "demo"), id="env-secret"),
        pytest.param(["--folder", "app-demo", "--name", CREDENTIAL], backups.sealed_rel("env-test", "app-demo"),
                     (CREDENTIAL, "platform-backups"), (CREDENTIAL, "platform-backups"), id="app-credential"),
        pytest.param(["--folder", "app-demo", "--name", CREDENTIAL], backups.sealed_rel("env-test", "app-demo"),
                     (None, None), (CREDENTIAL, None), id="name-filled-in"),
    ],
)  # fmt: skip
def test_seal_writes_each_secret_where_the_env_reads_it(
    root: Path, capsys: pytest.CaptureFixture[str], argv: list[str], rel: str, given: tuple, sealed: tuple
) -> None:
    """jarvis secrets encrypt writes other than one file of the whole Secret's ciphertext where render and the schema read it."""
    plain = root / "plain.yaml"
    plain.write_text(_secret(*given), encoding="utf-8")

    assert encrypt.main(["--env", "env-test", *argv, str(plain)]) == 0

    assert capsys.readouterr().out == f"{rel}\n"
    assert [path for path in _paths(root) if path.startswith("envs/") and (root / path).is_file()] == [rel]
    text = (root / rel).read_text(encoding="utf-8")
    assert "PLAINTEXT-MARKER" not in text and yaml.safe_load(text)["stringData"]["token"].startswith("ENC[")
    assert _opened(root, rel) == _sealed(*sealed)


@pytest.mark.parametrize(
    ("name", "namespace", "warns"),
    [
        pytest.param("alerts-notify", None, True, id="a-features"),
        pytest.param("alerts-notify", "flux-system", False, id="a-features-in-its-namespace"),
        # Ansible reads the k3s token; Flux never applies it.
        pytest.param("k3s-token", None, False, id="not-applied"),
    ],
)
def test_a_features_secret_without_a_namespace_is_sealed_with_a_warning(root: Path, capsys, name: str, namespace: str | None,
                                                                        warns: bool) -> None:
    """encrypt seals a feature's Secret that Flux can't apply, and says nothing."""
    plain = root / "plain.yaml"
    plain.write_text(_secret(name, namespace), encoding="utf-8")
    assert encrypt.main(["--env", "env-test", "--name", name, str(plain)]) == 0
    printed = capsys.readouterr()
    assert printed.out == f"envs/env-test/secrets/{name}.sops.yaml\n"
    assert printed.err == (f"WARN encrypt: {name} has no metadata.namespace, and Flux can't apply it without: its feature's"
                           " CONTRACT.md names it; add it, then seal it again with --force\n" if warns else "")


@pytest.mark.parametrize(
    ("seal", "env", "name", "plaintext", "message"),
    [
        pytest.param(encrypt.seal, "Not-valid", "sample-secret", _secret("sample-secret"), SEGMENTS, id="env-not-a-name"),
        pytest.param(encrypt.seal, "..", "sample-secret", _secret("sample-secret"), SEGMENTS, id="env-dotdot"),
        pytest.param(encrypt.seal, "a/b", "sample-secret", _secret("sample-secret"), SEGMENTS, id="env-slash"),
        pytest.param(encrypt.seal, "env-test", "..", _secret("sample-secret"), SEGMENTS, id="name-dotdot"),
        pytest.param(encrypt.seal, "env-test", "a/b", _secret("sample-secret"), SEGMENTS, id="name-slash"),
        pytest.param(encrypt.seal, "env-test", "Not-Valid", _secret("sample-secret"), SEGMENTS, id="name-not-a-name"),
        pytest.param(encrypt.seal, "env-missing", "sample-secret", _secret("sample-secret"), "env folder does not exist",
                     id="no-env-folder"),
        pytest.param(encrypt.seal, "env-linked", "sample-secret", _secret("sample-secret"),
                     "refusing a secret path outside envs/<env>/secrets", id="symlinked-secrets"),
        pytest.param(functools.partial(encrypt.seal, folder=".."), "env-test", "sample-secret", _secret("sample-secret"),
                     SEGMENTS, id="folder-dotdot"),
        pytest.param(encrypt.seal, "env-test", "sample-secret",
                     "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: sample-secret\ndata:\n  a: b\n", NOT_A_SECRET,
                     id="other-kind"),
        pytest.param(encrypt.seal, "env-test", "sample-secret", "- kind: Secret\n", NOT_A_SECRET, id="list"),
        pytest.param(encrypt.seal, "env-test", "sample-secret", "just text\n", NOT_A_SECRET, id="scalar"),
        pytest.param(encrypt.seal, "env-test", "sample-secret", "kind: Secret\nmetadata: sample-secret\n", NO_MAPPING, id="metadata-text"),
        pytest.param(encrypt.seal, "env-test", "sample-secret", "kind: Secret\nmetadata: [sample-secret]\n", NO_MAPPING, id="metadata-list"),
        pytest.param(encrypt.seal, "env-test", "sample-secret", "kind: Secret\nmetadata: {annotations: x}\n", NO_MAPPING, id="annotations-text"),
        pytest.param(encrypt.seal, "env-test", "sample-secret", _secret("another-name"), "metadata.name must match --name",
                     id="name-differs"),
    ],
)  # fmt: skip
def test_seal_refuses_before_sops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seal, env: str, name: str, plaintext: str, message: str
) -> None:  # fmt: skip
    """A bad env, folder, name, path or manifest reaches sops or makes a file, or one that can't be used exits as a refusal does."""
    monkeypatch.setenv("INSTANCE", str(tmp_path))
    for folder in ("Not-valid", "env-test", "env-linked"):
        (tmp_path / "envs" / folder).mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    (tmp_path / "envs" / "env-linked" / "secrets").symlink_to(tmp_path / "outside")
    bin_dir, marker = support.marker_sops(tmp_path)
    before = _paths(tmp_path)

    with pytest.raises(Refused if env == "env-linked" else Misused) as refused:
        seal(env, name, plaintext, sops_bin=str(bin_dir / "sops"))

    assert str(refused.value) == message
    assert not marker.exists() and _paths(tmp_path) == before


def test_seal_runs_sops_last_and_a_failed_run_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A call past every refusal doesn't reach sops, or a failed encrypt writes a file or doesn't name the file and sops's reason (the fake prints none: its exit status)."""
    monkeypatch.setenv("INSTANCE", str(tmp_path))
    (tmp_path / "envs" / "env-test").mkdir(parents=True)
    bin_dir, _marker = support.marker_sops(tmp_path)
    before = _paths(tmp_path)

    with pytest.raises(SopsError) as failed:
        encrypt.seal("env-test", "sample-secret", _secret("sample-secret"), sops_bin=str(bin_dir / "sops"))

    assert str(failed.value) == "sops could not encrypt envs/env-test/secrets/sample-secret.sops.yaml: exit status 99"
    assert _paths(tmp_path) == before | {"sops-ran"}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        pytest.param(None, "cannot read {plain}: No such file or directory", id="missing-file"),
        pytest.param(b"kind: Secret\nstringData: {token: \xff}\n", "cannot read {plain}: it is not UTF-8 text", id="not-utf-8"),
        pytest.param("\n", "empty input", id="empty"),
        pytest.param("kind: Secret\nstringData:\n  token: PLAINTEXT-MARKER\n bad: [\n", "the manifest is not YAML at line 4, column 2",
                     id="not-yaml"),
        # The parser's own problem here would quote the value.
        pytest.param("kind: Secret\nstringData:\n  token: *PLAINTEXT-MARKER\n", "the manifest is not YAML at line 3, column 10",
                     id="undefined-alias"),
    ],
)  # fmt: skip
def test_encrypt_says_why_it_cannot_read_the_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd,
                                                       text: str | bytes | None, message: str) -> None:
    """A manifest jarvis secrets encrypt cannot read or parse gets its text quoted, reaches sops, or prints more than one line."""
    monkeypatch.setenv("INSTANCE", str(tmp_path))
    (tmp_path / "envs" / "env-test").mkdir(parents=True)
    bin_dir, marker = support.marker_sops(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    plain = tmp_path / "plain.yaml"
    if text is not None:
        plain.write_bytes(text if isinstance(text, bytes) else text.encode())

    with pytest.raises(Misused) as refused:
        encrypt.main(["--env", "env-test", "--name", "sample-secret", str(plain)])

    # capfd reads the process fds, so a parser message printed on the way out fails here too.
    assert (str(refused.value), marker.exists(), capfd.readouterr()) == (message.format(plain=plain), False, ("", ""))


def test_encrypt_says_when_stdin_is_not_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """A manifest on stdin that isn't text gives a traceback, which can quote it."""
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"token: \xff\n"), encoding="utf-8"))
    with pytest.raises(Misused, match="^cannot read stdin: it is not UTF-8 text$"):
        encrypt.main(["--env", "env-test", "--name", "sample-secret"])


@pytest.mark.parametrize(
    ("flags", "rel", "name", "namespace"),
    [
        pytest.param(["--name", "sample-secret"], "envs/env-test/secrets/sample-secret.sops.yaml", "sample-secret",
                     "demo", id="env-secret"),
        pytest.param(["--folder", "app-demo", "--name", CREDENTIAL], backups.sealed_rel("env-test", "app-demo"), CREDENTIAL,
                     "platform-backups", id="app-credential"),
    ],
)  # fmt: skip
def test_seal_refuses_to_overwrite_a_sealed_secret_without_force(
    root: Path, flags: list[str], rel: str, name: str, namespace: str
) -> None:
    """jarvis secrets encrypt replaces a sealed file, an app's credential too, only with --force."""
    plain = root / "plain.yaml"
    argv = ["--env", "env-test", *flags, str(plain)]
    plain.write_text(_secret(name, namespace), encoding="utf-8")
    assert encrypt.main(argv) == 0
    sealed = (root / rel).read_bytes()
    plain.write_text(_secret(name, namespace, token="SECOND-VALUE"), encoding="utf-8")

    with pytest.raises(Refused) as refused:
        encrypt.main(argv)
    assert str(refused.value) == f"{root / rel} exists; pass --force to replace"
    assert (root / rel).read_bytes() == sealed

    assert encrypt.main([*argv, "--force"]) == 0
    assert _opened(root, rel) == _sealed(name, namespace, token="SECOND-VALUE")


@pytest.mark.parametrize(
    ("namespace", "outcome"),
    [
        pytest.param(None, "platform-backups", id="kept"),
        pytest.param("platform-backups", "platform-backups", id="the-same"),
        pytest.param("app-demo", NAMESPACE, id="another-refused"),
    ],
)  # fmt: skip
def test_a_replaced_secret_keeps_its_namespace(root: Path, namespace: str | None, outcome: str) -> None:
    """--force moves a replaced Secret out of its sealed file's namespace, or replaces the file with a manifest naming another."""
    rel = backups.sealed_rel("env-test", "app-demo")
    plain = root / "plain.yaml"
    argv = ["--env", "env-test", "--folder", "app-demo", "--name", CREDENTIAL, "--force", str(plain)]
    plain.write_text(_secret(CREDENTIAL, "platform-backups"), encoding="utf-8")
    assert encrypt.main(argv) == 0
    sealed = (root / rel).read_bytes()
    plain.write_text(_secret(CREDENTIAL, namespace, token="SECOND-VALUE"), encoding="utf-8")

    if outcome == NAMESPACE:
        with pytest.raises(Refused) as refused:
            encrypt.main(argv)
        assert (str(refused.value), (root / rel).read_bytes()) == (NAMESPACE.format(root / rel), sealed)
    else:
        assert encrypt.main(argv) == 0
        assert _opened(root, rel) == _sealed(CREDENTIAL, outcome, token="SECOND-VALUE")
