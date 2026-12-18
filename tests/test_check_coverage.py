"""Tests for the per-module coverage check that CI runs."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "check_coverage.py"
spec = importlib.util.spec_from_file_location("check_coverage", SCRIPT)
check_coverage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_coverage)


def report(**modules: tuple[int, float, list[int]]) -> dict:
    return {
        "files": {
            name: {
                "summary": {"num_statements": statements, "percent_covered": percent},
                "missing_lines": missing,
            }
            for name, (statements, percent, missing) in modules.items()
        }
    }


def test_only_modules_under_the_limit_are_reported():
    data = report(good=(10, 100.0, []), exact=(20, 95.0, [1]), low=(10, 94.9, [3, 4]))
    assert check_coverage.modules_below(data, 95.0) == [("low", 94.9, [3, 4])]


def test_modules_without_statements_never_fail():
    assert check_coverage.modules_below(report(empty=(0, 0.0, [])), 95.0) == []


@pytest.mark.parametrize(("percent", "exit_code"), [(96.0, 0), (80.0, 1)])
def test_the_exit_code_tells_whether_every_module_passes(tmp_path, monkeypatch, capsys, percent, exit_code):
    path = tmp_path / "coverage.json"
    path.write_text(json.dumps(report(module=(10, percent, [5]))), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["check_coverage.py", str(path)])
    assert check_coverage.main() == exit_code
    assert ("module: 80.0 percent" in capsys.readouterr().out) is (exit_code == 1)


def test_a_missing_report_is_an_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["check_coverage.py", str(tmp_path / "missing.json")])
    assert check_coverage.main() == 2
    assert "not found" in capsys.readouterr().out
