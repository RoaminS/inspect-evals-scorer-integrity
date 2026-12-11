"""pytest view of checks.py: regressions on the real scorers, controller, mutants."""

from __future__ import annotations

import pytest

import checks
import run_all

FLAG_GUARD, STRICT_RUNNER = checks.controller_modules()
BASELINE = {r.name: r for r in checks.baseline_suite()}
CONTROLLER = {r.name: r for r in checks.controller_suite(FLAG_GUARD, STRICT_RUNNER)}


def test_provenance_real_code_from_repos() -> None:
    result = checks.provenance()
    assert result.ok, result.observed


def test_baseline_expectations_cover_every_baseline_property() -> None:
    assert checks.baseline_names_exact(checks.baseline_suite())


@pytest.mark.parametrize("name", sorted(BASELINE))
def test_baseline_regression_is_reproduced(name: str) -> None:
    """The real upstream scorer violates the property, with the exact observation."""
    result = BASELINE[name]
    assert result.kind == "property"
    assert result.ok is False, result.observed
    assert checks.baseline_reproduced(result), result.observed


@pytest.mark.parametrize("name", sorted(CONTROLLER))
def test_controller_check(name: str) -> None:
    """Properties, witnesses and static checks pass; declared refusals refuse."""
    result = CONTROLLER[name]
    assert result.ok, (result.kind, result.observed)


def test_every_baseline_property_is_also_checked_on_the_controller() -> None:
    assert set(BASELINE) <= set(CONTROLLER)


def test_witnesses_cover_accept_and_reject() -> None:
    kinds = [r.kind for r in CONTROLLER.values()]
    assert kinds.count("witness_accept") >= 3
    assert kinds.count("witness_reject") >= 1


def test_mutants_are_defined_and_run_by_run_all() -> None:
    """Mutants run once, in run_all.py; their outcome is in results/latest_summary.json."""
    assert len(run_all.MUTANTS) >= 10
