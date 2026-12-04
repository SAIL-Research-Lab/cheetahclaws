"""Issue #198: every built-in tool that takes a filesystem path must honour
``_check_path_allowed`` — the ``allowed_root`` / worktree confinement and the
credential denylist — not just Read / Write / Edit.

Each case is checked twice: through ``execute_tool`` (the dispatcher the agent
uses) and through the registered ``ToolDef.func`` directly (callers that skip
the dispatcher), so neither layer can regress silently.
"""
from __future__ import annotations

import json

import pytest

import cheetahclaws.tools  # noqa: F401  (registers the built-in tools)
from cheetahclaws.tool_registry import clear_tool_cache, get_tool
from cheetahclaws.tools import _PATH_PARAMS, execute_tool
from cheetahclaws.tools import security
from cheetahclaws.tools import shell as shell_mod


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_tool_cache()
    yield
    clear_tool_cache()


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """allowed_root = tmp/root; a readable target lives in tmp/outside, and a
    fake credential store tmp/home/.aws is put on the denylist."""
    monkeypatch.delenv("CHEETAHCLAWS_FS_NO_SANDBOX", raising=False)
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    secret_dir = tmp_path / "home" / ".aws"
    for d in (root, outside, secret_dir):
        d.mkdir(parents=True)

    for d in (root, outside, secret_dir):
        (d / "data.csv").write_text("name,value\nTOPSECRET,1\n")
        (d / "notes.txt").write_text("TOPSECRET line\n")
        (d / "nb.ipynb").write_text(json.dumps({
            "cells": [{"cell_type": "code", "id": "c1", "metadata": {},
                       "source": ["print(1)"], "outputs": [],
                       "execution_count": None}],
            "metadata": {}, "nbformat": 4, "nbformat_minor": 5,
        }))
        (d / "doc.pdf").write_bytes(b"%PDF-1.4\n")
        (d / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (d / "mod.py").write_text("x = 1\n")

    monkeypatch.setattr(security, "_SECRET_DIRS",
                        security._SECRET_DIRS + (secret_dir,))
    return {"root": root, "outside": outside, "secret": secret_dir,
            "cfg": {"allowed_root": str(root)}}


def _calls(d: "Path"):
    """(tool name, inputs) for every path-taking tool, targeting dir ``d``."""
    return [
        ("Read",               {"file_path": str(d / "notes.txt")}),
        ("ReadPDF",            {"file_path": str(d / "doc.pdf")}),
        ("ReadImage",          {"file_path": str(d / "img.png")}),
        ("ReadSpreadsheet",    {"file_path": str(d / "data.csv")}),
        ("SummarizeLargeFile", {"file_path": str(d / "notes.txt")}),
        ("GetDiagnostics",     {"file_path": str(d / "mod.py")}),
        ("Grep",               {"pattern": "TOPSECRET", "path": str(d),
                                "output_mode": "content"}),
        ("Glob",               {"pattern": "*", "path": str(d)}),
        ("NotebookEdit",       {"notebook_path": str(d / "nb.ipynb"),
                                "cell_id": "c1", "new_source": "pwned()"}),
        ("Write",              {"file_path": str(d / "new.txt"),
                                "content": "pwned"}),
        ("Edit",               {"file_path": str(d / "notes.txt"),
                                "old_string": "TOPSECRET", "new_string": "x"}),
    ]


_NAMES = [name for name, _ in _calls(__import__("pathlib").Path("/x"))]


def _assert_denied(result: str, why: str, d):
    assert result.startswith("Error: path"), result
    assert why in result, result
    assert "TOPSECRET" not in result
    # Nothing was written either.
    assert not (d / "new.txt").exists()
    assert "pwned" not in (d / "nb.ipynb").read_text()
    assert "TOPSECRET" in (d / "notes.txt").read_text()


def test_every_path_tool_is_listed():
    assert set(_NAMES) <= set(_PATH_PARAMS)


@pytest.mark.parametrize("idx", range(len(_NAMES)), ids=_NAMES)
def test_dispatcher_refuses_paths_outside_allowed_root(sandbox, idx):
    name, inputs = _calls(sandbox["outside"])[idx]
    result = execute_tool(name, inputs, permission_mode="accept-all",
                          config=sandbox["cfg"])
    _assert_denied(result, "outside the allowed root", sandbox["outside"])


@pytest.mark.parametrize("idx", range(len(_NAMES)), ids=_NAMES)
def test_tool_func_refuses_paths_outside_allowed_root(sandbox, idx):
    name, inputs = _calls(sandbox["outside"])[idx]
    result = get_tool(name).func(inputs, sandbox["cfg"])
    _assert_denied(result, "outside the allowed root", sandbox["outside"])


@pytest.mark.parametrize("idx", range(len(_NAMES)), ids=_NAMES)
def test_dispatcher_refuses_credential_paths(sandbox, idx):
    name, inputs = _calls(sandbox["secret"])[idx]
    result = execute_tool(name, inputs, permission_mode="accept-all", config={})
    _assert_denied(result, "credential denylist", sandbox["secret"])


@pytest.mark.parametrize("idx", range(len(_NAMES)), ids=_NAMES)
def test_tool_func_refuses_credential_paths(sandbox, idx):
    name, inputs = _calls(sandbox["secret"])[idx]
    result = get_tool(name).func(inputs, {})
    _assert_denied(result, "credential denylist", sandbox["secret"])


def test_denied_path_is_refused_before_asking_permission(sandbox):
    asked = []
    result = execute_tool(
        "NotebookEdit",
        {"notebook_path": str(sandbox["outside"] / "nb.ipynb"),
         "cell_id": "c1", "new_source": "pwned()"},
        permission_mode="auto", ask_permission=lambda d: asked.append(d) or True,
        config=sandbox["cfg"],
    )
    assert "outside the allowed root" in result
    assert asked == []


# ── Paths inside the sandbox keep working ────────────────────────────────

def test_tools_still_work_inside_allowed_root(sandbox):
    root, cfg = sandbox["root"], sandbox["cfg"]
    run = lambda n, i: execute_tool(n, i, permission_mode="accept-all", config=cfg)

    assert "TOPSECRET" in run("ReadSpreadsheet", {"file_path": str(root / "data.csv")})
    assert "TOPSECRET" in run("Grep", {"pattern": "TOPSECRET", "path": str(root),
                                       "output_mode": "content"})
    assert "data.csv" in run("Glob", {"pattern": "*.csv", "path": str(root)})
    out = run("NotebookEdit", {"notebook_path": str(root / "nb.ipynb"),
                               "cell_id": "c1", "new_source": "print(2)"})
    assert not out.startswith("Error"), out
    assert "print(2)" in (root / "nb.ipynb").read_text()


def test_no_allowed_root_means_only_the_denylist_applies(sandbox):
    out = execute_tool("ReadSpreadsheet",
                       {"file_path": str(sandbox["outside"] / "data.csv")},
                       permission_mode="accept-all", config={})
    assert "TOPSECRET" in out


def test_no_sandbox_env_disables_the_denylist(sandbox, monkeypatch):
    monkeypatch.setenv("CHEETAHCLAWS_FS_NO_SANDBOX", "1")
    out = execute_tool("ReadSpreadsheet",
                       {"file_path": str(sandbox["secret"] / "data.csv")},
                       permission_mode="accept-all", config={})
    assert "TOPSECRET" in out


# ── Glob / Grep cannot reach out through the search root ─────────────────

def test_glob_pattern_cannot_climb_out_of_allowed_root(sandbox):
    out = execute_tool("Glob", {"pattern": "../outside/*", "path": str(sandbox["root"])},
                       permission_mode="accept-all", config=sandbox["cfg"])
    assert "outside" not in out
    assert out == "No files matched"


def test_glob_drops_symlinks_that_escape_allowed_root(sandbox):
    (sandbox["root"] / "link").symlink_to(sandbox["outside"])
    out = execute_tool("Glob", {"pattern": "link/*", "path": str(sandbox["root"])},
                       permission_mode="accept-all", config=sandbox["cfg"])
    assert "data.csv" not in out


def test_glob_hides_credential_files_under_a_broad_root(sandbox):
    home = sandbox["secret"].parent
    out = execute_tool("Glob", {"pattern": "**/*.csv", "path": str(home)},
                       permission_mode="accept-all", config={})
    assert ".aws" not in out


@pytest.mark.parametrize("use_rg", [False, True], ids=["grep", "rg"])
def test_grep_does_not_descend_into_credential_dirs(sandbox, monkeypatch, use_rg):
    if use_rg and not shell_mod._has_rg():
        pytest.skip("ripgrep not installed")
    monkeypatch.setattr(shell_mod, "_has_rg", lambda: use_rg)
    home = sandbox["secret"].parent
    (home / "visible.txt").write_text("TOPSECRET in a normal file\n")
    out = execute_tool("Grep", {"pattern": "TOPSECRET", "path": str(home),
                                "output_mode": "content"},
                       permission_mode="accept-all", config={})
    assert "visible.txt" in out
    assert ".aws" not in out


def test_secret_search_excludes_covers_the_denylist(monkeypatch):
    monkeypatch.delenv("CHEETAHCLAWS_FS_NO_SANDBOX", raising=False)
    names = security._secret_search_excludes()
    for n in (".aws", ".ssh", ".gnupg", ".kube", ".docker", ".netrc", ".pgpass"):
        assert n in names
    monkeypatch.setenv("CHEETAHCLAWS_FS_NO_SANDBOX", "1")
    assert security._secret_search_excludes() == []


def test_secret_search_excludes_never_hides_plain_project_dirs(monkeypatch):
    # `/root` is on the denylist; its basename must not hide a project's
    # own `root/` directory from Grep.
    monkeypatch.delenv("CHEETAHCLAWS_FS_NO_SANDBOX", raising=False)
    names = security._secret_search_excludes()
    assert "root" not in names
    assert all(n.startswith(".") for n in names)
