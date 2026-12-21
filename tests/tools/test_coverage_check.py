from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

HERE = Path(__file__).resolve().parent


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("coverage_check", HERE / "coverage_check.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["coverage_check"] = module
    spec.loader.exec_module(module)
    return module


cc = load()

MODEL = """
package P {
    requirement <'REQ-001'> a { doc /* a */ }
    requirement <'REQ-002'> b { doc /* b */ }
    requirement <'REQ-901'> c { doc /* c */ }
}
"""

CASES = """
| ID | Given and when | Then | Requirements |
|---|---|---|---|
| TC-01 | x | y | REQ-001, REQ-002 |
| TC-02 | **Deferred.** x | y | REQ-901 |
| TC-03 | x | y | REQ-901 |
"""


def make_repo(tmp_path: Path, model: str = MODEL, cases: str = CASES) -> Path:
    (tmp_path / "model").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "model" / "requirements.sysml").write_text(model, encoding="utf-8")
    (tmp_path / "docs" / "test-cases.md").write_text(cases, encoding="utf-8")
    return tmp_path


def test_all_covered_passes_and_reports_untested(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_repo(tmp_path)
    acceptance = root / "tests" / "acceptance"
    acceptance.mkdir(parents=True)
    (acceptance / "test_x.py").write_text('@pytest.mark.tc("TC-01")\ndef test(): ...\n')
    assert cc.main(["--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "TC-03" in out  # informational
    assert "TC-02" not in out.split("informational")[0].split(":")[-1]
    assert cc.main(["--root", str(root), "--strict-tests"]) == 1


def test_uncovered_requirement_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = make_repo(tmp_path, cases=CASES.replace("REQ-001, REQ-002", "REQ-001"))
    assert cc.main(["--root", str(root)]) == 1
    assert "REQ-002" in capsys.readouterr().err


def test_unknown_requirement_and_bad_row_fail(tmp_path: Path) -> None:
    cases = CASES + "| TC-04 | x | y | REQ-777 |\n| TC-05 | x | REQ-001 |\n"
    root = make_repo(tmp_path, cases=cases)
    report = cc.check(root)
    assert any("REQ-777" in e for e in report.errors)
    assert any("TC-05" in e for e in report.errors)


def test_real_repository_has_every_requirement_covered() -> None:
    report = cc.check(HERE.parents[1])
    assert not [e for e in report.errors if "without a test case" in e]
