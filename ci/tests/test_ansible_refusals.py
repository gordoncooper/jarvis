"""Core's Ansible refusals. jarvis site prints a failed task's message even under no_log (ansible-core 2.22 censors only
the JSON result), so no_log can't hide a secret a message names, and it hides the message from the JSON result, where
the operator's fix is."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import yaml
from ansible_role_proof import ANSIBLE_DIR

_REFUSALS = ("ansible.builtin.assert", "ansible.builtin.fail")
_MESSAGES = ("fail_msg", "msg", "success_msg")


def _files() -> list[Path]:
    """Every file of core's Ansible that holds tasks: the playbooks, the shared task files, and each role's tasks and
    handlers."""
    return sorted({*ANSIBLE_DIR.glob("*.yml"), *ANSIBLE_DIR.glob("tasks/*.yml"), *ANSIBLE_DIR.glob("roles/*/tasks/*.yml"),
                   *ANSIBLE_DIR.glob("roles/*/handlers/*.yml")})


def _tasks(tasks: list[dict] | None, hidden: bool = False) -> Iterator[tuple[dict, bool]]:
    """Each task and whether no_log covers it, a block's tasks in place of the block, under the block's no_log."""
    for task in tasks or []:
        covered = bool(task.get("no_log", hidden))
        if "block" in task:
            for part in ("block", "rescue", "always"):
                yield from _tasks(task.get(part), covered)
        else:
            yield task, covered


def _all_tasks() -> Iterator[tuple[str, dict, bool]]:
    """(file, task, hidden) for every task core's Ansible runs, plays' own sections included."""
    for path in _files():
        for doc in yaml.safe_load(path.read_text(encoding="utf-8")) or []:
            name = str(path.relative_to(ANSIBLE_DIR))
            if "hosts" in doc:
                for section in ("pre_tasks", "tasks", "post_tasks", "handlers"):
                    yield from ((name, task, hidden) for task, hidden in _tasks(doc.get(section)))
            else:
                yield from ((name, task, hidden) for task, hidden in _tasks([doc]))


def _set(task: dict) -> set[str]:
    """The variables a task sets: what it registers, and a set_fact's keys."""
    facts = task.get("ansible.builtin.set_fact") or {}
    return {*([task["register"]] if "register" in task else []), *(key for key in facts if key != "cacheable")}


def test_refusals_show_their_messages_which_name_nothing_hidden() -> None:
    """Rule: every assert and fail shows its own message (no no_log, its own, a block's or an import's), and no
    message names a variable a no_log task sets."""
    tasks = list(_all_tasks())
    hidden = set().union(*(_set(task) for _, task, covered in tasks if covered))
    refusals = [(path, task, covered) for path, task, covered in tasks if any(module in task for module in _REFUSALS)]
    # A rename can't empty the check: the age key's refusals and the k3s token's are among them.
    assert {"flux_sops_age_key_content", "k3s_server_token"} <= hidden and len(refusals) > 20
    assert [f"{path}: {task['name']}" for path, task, covered in refusals if covered] == []
    # An import's no_log, like a block's, would cover the refusals in the file it brings in.
    imports = ("ansible.builtin.import_tasks", "ansible.builtin.include_tasks", "ansible.builtin.import_role",
               "ansible.builtin.include_role")
    assert [f"{path}: {task['name']}" for path, task, covered in tasks if covered and any(key in task for key in imports)] == []
    named = [
        (f"{path}: {task['name']}", variable)
        for path, task, _ in refusals
        for module in _REFUSALS if module in task
        for key in _MESSAGES
        for variable in sorted(hidden)
        if re.search(rf"\b{variable}\b", str((task[module] or {}).get(key, "")))
    ]
    assert named == []
