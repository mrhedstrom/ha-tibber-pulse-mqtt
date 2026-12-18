"""Tests for the parts of scripts/run_hassfest.py that decide whether its cache can be used."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "run_hassfest.py"
spec = importlib.util.spec_from_file_location("run_hassfest", SCRIPT)
run_hassfest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_hassfest)

VERSION = "2026.12.0"


@pytest.fixture
def venv(tmp_path, monkeypatch):
    """A virtual environment folder with the version marker but no Python in it."""
    folder = tmp_path / "venv"
    folder.mkdir()
    (folder / ".hassfest-version").write_text(VERSION)
    monkeypatch.setattr(run_hassfest, "VENV", folder)
    return folder


def test_a_cached_environment_whose_python_is_gone_is_not_usable(venv):
    assert run_hassfest.venv_is_usable(VERSION) is False


def test_an_environment_for_another_version_is_not_usable(venv, monkeypatch):
    monkeypatch.setattr(run_hassfest, "venv_python", lambda: Path(sys.executable))
    assert run_hassfest.venv_is_usable("2026.11.0") is False


def test_a_working_environment_for_the_version_is_reused(venv, monkeypatch):
    monkeypatch.setattr(run_hassfest, "venv_python", lambda: Path(sys.executable))
    assert run_hassfest.venv_is_usable(VERSION) is True


def test_a_python_without_home_assistant_is_not_usable(venv, monkeypatch):
    monkeypatch.setattr(run_hassfest, "venv_python", lambda: Path(sys.executable))
    monkeypatch.setattr(run_hassfest.subprocess, "run", _failing_run)
    assert run_hassfest.venv_is_usable(VERSION) is False


def _failing_run(command, **kwargs):
    raise run_hassfest.subprocess.CalledProcessError(1, command)


def test_a_broken_environment_is_built_again(venv, monkeypatch):
    commands: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        commands.append([str(part) for part in cmd])
        run_hassfest.VENV.mkdir(exist_ok=True)  # what creating the environment does

    monkeypatch.setattr(run_hassfest, "run", fake_run)
    run_hassfest.ensure_venv(VERSION)
    assert any("venv" in command for command in commands)
    assert any(f"homeassistant=={VERSION}" in command for command in commands)


def test_a_working_environment_is_left_alone(venv, monkeypatch):
    monkeypatch.setattr(run_hassfest, "venv_python", lambda: Path(sys.executable))
    monkeypatch.setattr(run_hassfest, "run", lambda cmd, **kwargs: pytest.fail("rebuilt a working environment"))
    run_hassfest.ensure_venv(VERSION)
