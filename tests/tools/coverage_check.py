"""Requirement coverage check (design.md §12, docs/test-cases.md §1).

1. Every ``REQ-nnn`` in ``model/requirements.sysml`` must appear in a TC row of
   ``docs/test-cases.md``. A missing one fails the check, as do duplicate IDs, TC rows that
   name an unknown requirement, and malformed rows.
2. Every TC row needs a test marked ``@pytest.mark.tc("TC-nn")`` under
   ``tests/acceptance``. TCs without one are reported; this part is informational until
   their increment is built (``--strict-tests`` makes it fail). Deferred TCs are excluded.

Standard library only. Exit codes: 0 pass, 1 coverage failure, 2 input files missing.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

REQ_DEF = re.compile(r"requirement\s+<'(REQ-\d+)'>")
TC_ROW = re.compile(r"^\|\s*(TC-\d+)\s*\|(.*)$", re.MULTILINE)
REQ_REF = re.compile(r"REQ-\d+")
TC_MARK = re.compile(r"""mark\.tc\(\s*["'](TC-\d+)["']\s*\)""")
DEFERRED = re.compile(r"\*\*Deferred\.?\*\*", re.IGNORECASE)
TC_COLUMNS = 4  # ID | Given and when | Then | Requirements


@dataclass
class Report:
    requirements: list[str] = field(default_factory=list)
    cases: dict[str, set[str]] = field(default_factory=dict)
    deferred: set[str] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)
    untested: list[str] = field(default_factory=list)
    tested: set[str] = field(default_factory=set)


def _sort_key(identifier: str) -> int:
    return int(identifier.split("-")[1])


def check(root: Path) -> Report:
    report = Report()
    model = (root / "model" / "requirements.sysml").read_text(encoding="utf-8")
    cases_md = (root / "docs" / "test-cases.md").read_text(encoding="utf-8")

    report.requirements = REQ_DEF.findall(model)
    duplicates = sorted({r for r in report.requirements if report.requirements.count(r) > 1})
    if duplicates:
        report.errors.append(f"duplicate requirement IDs: {', '.join(duplicates)}")

    seen_cases: list[str] = []
    for case_id, rest in TC_ROW.findall(cases_md):
        seen_cases.append(case_id)
        cells = rest.rstrip().rstrip("|").split("|")
        if len(cells) != TC_COLUMNS - 1:
            report.errors.append(
                f"{case_id}: expected {TC_COLUMNS} columns, found {len(cells) + 1}"
            )
            continue
        refs = set(REQ_REF.findall(cells[-1]))
        report.cases[case_id] = refs
        if DEFERRED.search(cells[0]):
            report.deferred.add(case_id)
    duplicate_cases = sorted({c for c in seen_cases if seen_cases.count(c) > 1}, key=_sort_key)
    if duplicate_cases:
        report.errors.append(f"duplicate test case IDs: {', '.join(duplicate_cases)}")

    covered = set().union(*report.cases.values()) if report.cases else set()
    known = set(report.requirements)
    missing = sorted(known - covered, key=_sort_key)
    if missing:
        report.errors.append(f"requirements without a test case: {', '.join(missing)}")
    for case_id, refs in sorted(report.cases.items(), key=lambda item: _sort_key(item[0])):
        unknown = sorted(refs - known, key=_sort_key)
        if unknown:
            report.errors.append(f"{case_id} names unknown requirements: {', '.join(unknown)}")
        if not refs:
            report.errors.append(f"{case_id} names no requirement")

    acceptance = root / "tests" / "acceptance"
    if acceptance.is_dir():
        for path in acceptance.rglob("*.py"):
            report.tested.update(TC_MARK.findall(path.read_text(encoding="utf-8")))
    report.untested = sorted(
        (c for c in report.cases if c not in report.deferred and c not in report.tested),
        key=_sort_key,
    )
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument(
        "--strict-tests", action="store_true", help="fail when a test case has no test"
    )
    args = parser.parse_args(argv)
    try:
        report = check(args.root)
    except FileNotFoundError as exc:
        print(f"coverage-check: {exc}", file=sys.stderr)
        return 2

    active = len(report.cases) - len(report.deferred)
    print(
        f"requirements: {len(report.requirements)}; test cases: {len(report.cases)} "
        f"({len(report.deferred)} deferred); cases with a test: "
        f"{len([c for c in report.cases if c in report.tested])}/{active}"
    )
    if report.untested:
        print(f"test cases without a test (informational): {', '.join(report.untested)}")
    stray = sorted(report.tested - set(report.cases), key=_sort_key)
    if stray:
        report.errors.append(f"tests marked with unknown test cases: {', '.join(stray)}")
    if args.strict_tests and report.untested:
        report.errors.append("test cases without a test (--strict-tests)")
    for error in report.errors:
        print(f"ERROR: {error}", file=sys.stderr)
    if report.errors:
        return 1
    print("coverage-check: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
