"""ci/select-tests: what a pull request runs, from the files it changes and what moved in them."""

from __future__ import annotations

import json

import pytest

from support import git, load_script

select_tests = load_script("ci", "select-tests")


def _path(words: str) -> str:
    """A repository path from its words: this file may not hold one whole, which would narrow a Renovate pull request on that file to this test (ci/tests/README.md)."""
    return words.replace(" ", "/")


def _change(*names: str, before: dict[str, str] | None = None, after: dict[str, str] | None = None):
    return select_tests.Change(list(names), before or {}, after or {})


def _runs(workflow: str, before: dict[str, str], after: dict[str, str]) -> bool:
    """Whether a pull request that turns the files in before into those in after starts the workflow."""
    names = sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))
    return select_tests.runs(workflow, _change(*names, before=before, after=after))


def test_docs_only_runs_no_tests() -> None:
    """A change to docs only (*.md, LICENSE) runs no tests; the rule checks still run."""
    assert select_tests.tests("agent/docs", _change("README.md", "docs/deploy.md", "LICENSE")) == "none"


def test_a_non_renovate_change_runs_everything() -> None:
    """Only Renovate branches get a subset; any other code change runs the whole suite."""
    assert select_tests.tests("agent/x", _change("README.md", "core/platform/kyverno/rbac.yaml")) == "all"
    assert select_tests.tests("agent/x", _change()) == "all"


def test_a_renovate_bump_runs_the_tests_its_file_reaches(tmp_path, monkeypatch) -> None:
    """A CLI or Python pin bump runs less than the whole suite, or an image bump misses a test naming its file or folder, or the flux build."""
    assert select_tests.tests("renovate/kubeconform", _change("mise.toml", "mise.lock")) == "all"
    image = select_tests.tests("renovate/k8s-gateway", _change("core/feature/app-dns/helmrelease.yaml")).split()
    assert "ci/tests/test_flux_entry.py" in image and "ci/tests/test_k3s.py" not in image
    # This file names that one whole, so a suite of two shows the folder alone selecting a test.
    (tmp_path / "test_folder.py").write_text("core/feature/app-dns", encoding="utf-8")
    (tmp_path / "test_other.py").write_text("core/platform/kyverno", encoding="utf-8")
    monkeypatch.setattr(select_tests, "TESTS", tmp_path)
    assert select_tests.tests("renovate/k8s-gateway", _change("core/feature/app-dns/helmrelease.yaml")) == "ci/tests/test_folder.py"


def test_a_renovate_change_it_cannot_place_runs_everything() -> None:
    """A file no test names, or one every test can reach, runs the whole suite."""
    # Built here, so this file does not name it.
    assert select_tests.tests("renovate/x", _change("/".join(("unplaced", "new.file")))) == "all"
    assert select_tests.tests("renovate/python-dev", _change("pyproject.toml", "uv.lock")) == "all"


# What each path starts: (path, e2e, quickstart).
@pytest.mark.parametrize(
    ("path", "e2e", "quickstart"),
    [
        pytest.param(_path("core platform kyverno rbac.yaml"), True, True, id="core"),
        pytest.param(_path("jarvis cli up.py"), True, True, id="the-cli"),
        pytest.param(_path("schema cluster-vars.schema.json"), True, True, id="schema"),
        pytest.param(_path("infra inventory roles"), True, True, id="inventory"),
        pytest.param(_path("infra ansible group_vars all.yml"), True, True, id="group-vars"),
        pytest.param(_path("infra ansible ansible.cfg"), True, True, id="ansible-cfg"),
        pytest.param(_path("infra ansible roles k3s tasks main.yml"), True, True, id="a-role-e2e-runs"),
        pytest.param(_path("infra ansible roles flux-operator tasks main.yml"), True, True, id="the-role-e2e-bootstraps-flux-with"),
        pytest.param(_path("infra ansible roles backups tasks main.yml"), True, True, id="a-role-the-old-rule-started-e2e-for"),
        pytest.param(_path("infra ansible roles base-os tasks main.yml"), False, True, id="a-role-only-quickstart-runs"),
        pytest.param(_path("infra ansible site.yml"), False, True, id="a-play-only-quickstart-runs"),
        pytest.param(_path("ci e2e cluster"), True, False, id="e2e-scripts"),
        pytest.param(_path("ci tests sample.py"), True, False, id="e2e-sample-env"),
        pytest.param(_path(".github workflows e2e.yml"), True, False, id="e2e-workflow"),
        pytest.param(_path("docs quickstart.md"), False, True, id="the-quickstart-doc"),
        pytest.param(_path("ci quickstart script"), False, True, id="quickstart-script"),
        pytest.param(_path(".github workflows quickstart.yml"), False, True, id="quickstart-workflow"),
        pytest.param(_path("ci select-tests"), True, True, id="the-selector-itself"),
        pytest.param(_path("ci tests test_verify.py"), False, False, id="a-test"),
        pytest.param(_path(".github workflows ci.yml"), False, False, id="the-ci-workflow"),
        pytest.param(_path("docs operations.md"), False, False, id="a-doc"),
        pytest.param(_path("core feature gpu CONTRACT.md"), False, False, id="markdown-under-core"),
        pytest.param(_path("jarvis kit agents AGENTS.md"), False, False, id="markdown-under-jarvis"),
        pytest.param(_path("infra ansible README.md"), False, False, id="markdown-under-infra"),
    ],
)
def test_a_pull_request_starts_the_workflows_its_paths_reach(path: str, e2e: bool, quickstart: bool) -> None:
    """Each workflow starts for its own code and scripts, and markdown starts neither but the Quickstart's own doc."""
    change = _change(path)
    assert (select_tests.runs("e2e", change), select_tests.runs("quickstart", change)) == (e2e, quickstart)


def test_a_pull_request_that_changes_nothing_starts_neither_workflow() -> None:
    """No changed file reaches no cluster."""
    assert (select_tests.runs("e2e", _change()), select_tests.runs("quickstart", _change())) == (False, False)


@pytest.mark.parametrize(
    "event",
    [pytest.param("schedule", id="nightly"), pytest.param("push", id="a-tag-or-main"), pytest.param("workflow_dispatch", id="by-hand")],
)
@pytest.mark.parametrize(("what", "everything"), [pytest.param("suite", "all", id="suite"), pytest.param("e2e", "true", id="e2e"), pytest.param("quickstart", "true", id="quickstart")])
def test_everything_but_a_pull_request_runs_everything(event: str, what: str, everything: str, capsys) -> None:
    """Nightly, a tag, main and a dispatch run each workflow and the whole suite, whatever changed."""
    assert select_tests.main([what, "--event", event]) == 0
    assert capsys.readouterr().out == f"{everything}\n"


# A uv.lock's packages and what each pulls in: the root runs pyyaml and jsonschema (which pulls attrs); the ops group,
# ansible (jinja2, which pulls markupsafe, and packaging); the dev group adds the test and lint packages (pytest
# pulls iniconfig and packaging, too) and kubernetes. fqdn is nobody's dependency, unless the project asks for jsonschema's
# `format` extra.
_GRAPH = {
    "pyyaml": [], "jsonschema": ["attrs"], "attrs": [], "ansible": ["jinja2", "packaging"], "jinja2": ["markupsafe"],
    "markupsafe": [], "packaging": [], "kubernetes": [], "pytest": ["iniconfig", "packaging"], "iniconfig": [],
    "pytest-xdist": ["pytest", "execnet"], "execnet": [], "ruff": [], "fqdn": [],
}


def _lock(moved: str | None = None, *, python: str = ">=3.13", extra: bool = False) -> str:
    """A uv.lock; `moved` has another version, and `extra` has the project ask for jsonschema's `format`."""
    names = lambda items: "[" + ", ".join(f"{{ name = {json.dumps(name)} }}" for name in items) + "]"  # noqa: E731
    root = (
        f'[[package]]\nname = "jarvis"\nversion = "0"\nsource = {{ editable = "." }}\ndependencies = {names(["pyyaml", "jsonschema"])}\n\n'
        f'[package.dev-dependencies]\nops = {names(["ansible"])}\n'
        f'dev = {names(["ansible", "kubernetes", "pytest", "pytest-xdist", "ruff"])}\n\n'
    )
    packages = "".join(
        f'[[package]]\nname = "{name}"\nversion = "{"2.0" if name == moved else "1.0"}"\n'
        f'source = {{ registry = "https://pypi.org/simple" }}\ndependencies = {names(deps)}\n'
        + ('[package.optional-dependencies]\nformat = [{ name = "fqdn" }]\n' if name == "jsonschema" else "")
        + "\n"
        for name, deps in _GRAPH.items()
    )
    if extra:
        root = root.replace('{ name = "jsonschema" }', '{ name = "jsonschema", extra = ["format"] }', 1)
    return f'version = 1\nrequires-python = "{python}"\n\n{root}{packages}'


@pytest.mark.parametrize(
    ("moved", "e2e", "quickstart"),
    [
        pytest.param("pyyaml", True, True, id="a-project-dependency"),
        pytest.param("attrs", True, True, id="what-a-project-dependency-pulls-in"),
        pytest.param("ansible", True, True, id="the-ops-group"),
        pytest.param("markupsafe", True, True, id="what-ansible-pulls-in-two-levels-down"),
        pytest.param("packaging", True, True, id="what-ansible-and-pytest-both-pull-in"),
        pytest.param("kubernetes", True, False, id="what-only-e2e-runs"),
        pytest.param("pytest", False, False, id="a-test-package"),
        pytest.param("pytest-xdist", False, False, id="another-test-package"),
        pytest.param("iniconfig", False, False, id="what-only-pytest-pulls-in"),
        pytest.param("ruff", False, False, id="a-lint-package"),
    ],
)
def test_a_lock_starts_the_workflows_that_run_the_package_that_moved(moved: str, e2e: bool, quickstart: bool) -> None:
    """A package the CLI runs, or what it pulls in, starts e2e and quickstart; one only the tests or lint run starts neither."""
    before, after = {"uv.lock": _lock()}, {"uv.lock": _lock(moved)}
    assert (_runs("e2e", before, after), _runs("quickstart", before, after)) == (e2e, quickstart)


@pytest.mark.parametrize(
    ("extra", "runs"),
    [pytest.param(True, True, id="the-project-asks-for-the-extra"), pytest.param(False, False, id="nobody-asks-for-it")],
)
def test_what_an_extra_of_a_project_dependency_pulls_in_starts_both_workflows(extra: bool, runs: bool) -> None:
    """A package that only an extra of the project's own dependency needs runs with the CLI when the project asks for the extra."""
    before, after = {"uv.lock": _lock(extra=extra)}, {"uv.lock": _lock("fqdn", extra=extra)}
    assert (_runs("e2e", before, after), _runs("quickstart", before, after)) == (runs, runs)


def test_a_package_the_cli_starts_to_run_starts_both_workflows() -> None:
    """A dependency that moves from the dev group to the project's own runs with no version change."""
    before = {"uv.lock": _lock()}
    after = {"uv.lock": _lock().replace('{ name = "jsonschema" }]', '{ name = "jsonschema" }, { name = "ruff" }]', 1)}
    assert (_runs("e2e", before, after), _runs("quickstart", before, after)) == (True, True)


_PYPROJECT = """
[build-system]
requires = ["uv_build>=0.13.10,<0.14"]
build-backend = "uv_build"

[project]
name = "jarvis"
requires-python = ">=3.13"
dependencies = ["PyYAML==6.0.4"]

[dependency-groups]
ops = ["ansible==15.1.0"]
dev = [{include-group = "ops"}, "pytest==9.2.0"]

[tool.uv]
exclude-newer = "3 days"

[tool.ruff]
line-length = 120
"""


@pytest.mark.parametrize(
    ("old", "new", "runs"),
    [
        pytest.param("line-length = 120", "line-length = 100", False, id="ruff-settings"),
        pytest.param('"pytest==9.2.0"', '"pytest==9.3.0"', False, id="the-dev-group"),
        pytest.param('"PyYAML==6.0.4"', '"PyYAML==6.0.5"', True, id="a-project-dependency"),
        pytest.param('"ansible==15.1.0"', '"ansible==15.2.0"', True, id="the-ops-group"),
        pytest.param('requires-python = ">=3.13"', 'requires-python = ">=3.14"', True, id="the-python-version"),
        pytest.param('build-backend = "uv_build"', 'build-backend = "other"', True, id="the-build-backend"),
        pytest.param('exclude-newer = "3 days"', 'exclude-newer = "5 days"', True, id="how-the-lock-resolves"),
    ],
)
def test_pyproject_starts_the_workflows_only_for_what_the_cli_runs(old: str, new: str, runs: bool) -> None:
    """The project's own dependencies, the ops group, the Python version and the build start both workflows; lint and test settings, neither."""
    before, after = {"pyproject.toml": _PYPROJECT}, {"pyproject.toml": _PYPROJECT.replace(old, new)}
    assert (_runs("e2e", before, after), _runs("quickstart", before, after)) == (runs, runs)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param({".python-version": "3.13\n"}, {".python-version": "3.14\n"}, id="the-pin"),
        pytest.param({"uv.lock": _lock()}, {"uv.lock": _lock(python=">=3.14")}, id="the-lock's-requirement"),
    ],
)
def test_a_new_python_version_starts_both_workflows(before: dict[str, str], after: dict[str, str]) -> None:
    """The Python version is what every package and the CLI run on."""
    assert (_runs("e2e", before, after), _runs("quickstart", before, after)) == (True, True)


_MISE = """
[settings]
lockfile = true

[tools]
sops = "3.13.3"
kubectl = "1.37.4"

[tasks.deps]
run = ["mise install --locked"]
"""
_MISE_LOCK = '[[tools.sops]]\nversion = "3.13.3"\n\n[tools.sops."platforms.linux-x64"]\nchecksum = "sha256:aa"\n'
_MISE_DEV = """
[tools]
k3d = "5.9.0"
etcd = { version = "3.7.5", os = ["linux"] }
"github:restic/rest-server" = { version = "v0.15.0", bin = "rest-server" }
"aqua:kubernetes/kubernetes/kube-apiserver" = { version = "1.37.4", os = ["linux"] }

[vars]
uv_groups = ""
"""
_MISE_DEV_LOCK = '[[tools.k3d]]\nversion = "5.9.0"\n\n[tools.k3d."platforms.linux-x64"]\nchecksum = "sha256:bb"\n'


@pytest.mark.parametrize(
    ("path", "old", "new", "e2e", "quickstart"),
    [
        pytest.param("mise.toml", 'sops = "3.13.3"', 'sops = "3.14.0"', True, True, id="a-tool-the-cli-runs"),
        pytest.param("mise.toml", "lockfile = true", "lockfile = false", True, True, id="how-mise-installs"),
        pytest.param("mise.toml", "mise install --locked", "mise install", True, True, id="the-deps-task"),
        pytest.param("mise.toml", "[tools]", "# Every tool the CLI runs.\n[tools]", False, False, id="a-comment"),
        pytest.param("mise.lock", "sha256:aa", "sha256:cc", True, True, id="the-lock-alone-for-a-cli-tool"),
        pytest.param("mise.dev.toml", 'k3d = "5.9.0"', 'k3d = "5.10.0"', True, False, id="the-tool-e2e-runs"),
        pytest.param("mise.dev.lock", "sha256:bb", "sha256:cc", True, False, id="its-lock-alone"),
        pytest.param("mise.dev.toml", 'version = "3.7.5"', 'version = "3.7.6"', False, False, id="the-tests-etcd"),
        pytest.param("mise.dev.toml", 'version = "v0.15.0"', 'version = "v0.16.0"', False, False, id="the-tests-rest-server"),
        pytest.param("mise.dev.toml", 'version = "1.37.4"', 'version = "1.37.5"', False, False, id="the-tests-api-server"),
        pytest.param("mise.dev.toml", 'uv_groups = ""', 'uv_groups = "--no-dev"', True, False, id="what-the-dev-file-sets-besides-tools"),
    ],
)
def test_a_mise_pin_starts_the_workflows_that_install_and_run_its_tool(path, old, new, e2e, quickstart) -> None:
    """A tool the CLI runs starts both workflows; a dev-only tool only the one that runs it; the tests' own tools, neither."""
    files = {"mise.toml": _MISE, "mise.lock": _MISE_LOCK, "mise.dev.toml": _MISE_DEV, "mise.dev.lock": _MISE_DEV_LOCK}
    after = {**files, path: files[path].replace(old, new)}
    assert after[path] != files[path]
    assert (_runs("e2e", files, after), _runs("quickstart", files, after)) == (e2e, quickstart)


def test_a_pin_file_that_does_not_parse_starts_both_workflows() -> None:
    """A lock this cannot read is not judged: it runs what it ran before."""
    before, after = {"uv.lock": _lock()}, {"uv.lock": _lock() + "\nnot toml ["}
    assert (_runs("e2e", before, after), _runs("quickstart", before, after)) == (True, True)


def _branch_from_main(tmp_path) -> None:
    """A repository on branch `branch` that left main when it held core/a.yaml and the lock."""
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "config", "user.email", "t@example.com")
    (tmp_path / "uv.lock").write_text(_lock(), encoding="utf-8")
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "a.yaml").write_text("a: 1\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    git(tmp_path, "switch", "-qc", "branch")


def test_a_pull_request_is_judged_against_where_it_left_main_not_main_s_tip(tmp_path) -> None:
    """Main moving a runtime package after the branch left it does not start the branch's workflows; the branch's own test-only bump leaves them off."""
    _branch_from_main(tmp_path)
    (tmp_path / "uv.lock").write_text(_lock("ruff"), encoding="utf-8")
    git(tmp_path, "commit", "-qam", "bump ruff")
    git(tmp_path, "switch", "-q", "main")
    (tmp_path / "uv.lock").write_text(_lock("pyyaml"), encoding="utf-8")
    git(tmp_path, "commit", "-qam", "main bumps pyyaml")
    git(tmp_path, "switch", "-q", "branch")
    change = select_tests.Change.from_git("main", repo=tmp_path)
    assert change.names == ["uv.lock"]
    assert (select_tests.runs("e2e", change), select_tests.runs("quickstart", change)) == (False, False)


def test_moving_a_file_out_of_core_counts_as_a_change_to_core(tmp_path) -> None:
    """A rename names both paths, so a file moved to a doc folder still starts the workflows that ran it."""
    _branch_from_main(tmp_path)
    (tmp_path / "docs").mkdir()
    git(tmp_path, "mv", "core/a.yaml", "docs/a.yaml")
    git(tmp_path, "commit", "-qm", "move")
    change = select_tests.Change.from_git("main", repo=tmp_path)
    assert change.names == ["core/a.yaml", "docs/a.yaml"]
    assert (select_tests.runs("e2e", change), select_tests.runs("quickstart", change)) == (True, True)


def test_a_release_pr_runs_only_e2e_upgrade_when_diff_stays_within_release_files() -> None:
    """A release/* PR touching only CHANGELOG.md, docs/quickstart.md and .github/workflows/e2e.yml runs only upgrade."""
    release_diff = _change("CHANGELOG.md", _path("docs quickstart.md"), _path(".github workflows e2e.yml"))
    assert select_tests.tests("release/v0.12.2", release_diff) == "none"
    assert select_tests.runs("e2e", release_diff, "release/v0.12.2") is False
    assert select_tests.runs("quickstart", release_diff, "release/v0.12.2") is False
    assert select_tests.runs("upgrade", release_diff, "release/v0.12.2") is True

    # Non-release branch touching the exact same files falls back to normal selection (never skipped)
    assert select_tests.tests("agent/edit", release_diff) == "all"
    assert select_tests.runs("e2e", release_diff, "agent/edit") is True
    assert select_tests.runs("quickstart", release_diff, "agent/edit") is True
    assert select_tests.runs("upgrade", release_diff, "agent/edit") is False

    # Any extra file on a release/* branch falls back to normal selection so code cannot ride along unchecked
    with_code = _change("CHANGELOG.md", _path("docs quickstart.md"), _path("jarvis cli up.py"))
    assert select_tests.tests("release/v0.12.2", with_code) == "all"
    assert select_tests.runs("e2e", with_code, "release/v0.12.2") is True
    assert select_tests.runs("quickstart", with_code, "release/v0.12.2") is True
    assert select_tests.runs("upgrade", with_code, "release/v0.12.2") is False

    # Empty diff on a release/* branch does not count as a release PR
    assert select_tests.runs("upgrade", _change(), "release/v0.12.2") is False
