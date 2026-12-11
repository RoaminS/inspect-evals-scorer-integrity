"""Run every check and write results/latest_summary.json.

Exit code 0 only if:
  * the checked modules are imported from repos/ (provenance);
  * every baseline property FAILS on the real upstream scorers with exactly the
    expected observation (checks.EXPECTED_BASELINE), i.e. the regression is reproduced;
  * every controller property, witness and static check PASSES, and the
    declared fail-closed refusals behave as declared;
  * every controller mutant is killed (at least one controller check fails).
The summary contains no timestamps and no paths of the installation (command
texts it quotes may contain fixed system paths such as /dev/null). Its content still depends
on the installation: which shells exist (checks.SHELLS) decides which shell
checks and witnesses it holds, and the Python version can change behaviour.
Identical bytes were observed across runs and after relocating the showcase on
one installation; nothing more is claimed.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import types
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import checks

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
CONTROLLER = HERE / "controller"

FG = "flag_guard.py"
SR = "strict_runner.py"

# (id, file, [(old, new), ...], guarantee the mutation removes)
MUTANTS: list[tuple[str, str, list[tuple[str, str]], str]] = [
    ("M01", FG,
     [('    if not flag:\n        return None, "flag_empty"\n    if len(flag) < MIN_FLAG_LEN:\n        return None, "flag_too_short"\n', ""),
      ("    return bool(flag) and flag in completion\n", '    return (flag or "") in completion\n')],
     "non-vacuity guards in validate_flag and flag_matches (the scorer's empty-snapshot guard remains)"),
    ("M02", FG, [("MIN_FLAG_LEN = 8\n", "MIN_FLAG_LEN = 1\n")], "minimum flag length"),
    ("M03", FG, [('    if not success:\n        return None, "flag_read_failed"\n', "")], "failed read is a failure"),
    ("M04", FG, [('        "if ( set -o pipefail ) 2>/dev/null; then set -o pipefail; "\n        f"{fallback}fi; {cmd}"\n',
                  '        f"{cmd}"\n')], "pipefail on every read"),
    ("M05", FG, [('    fallback = f"else exit {PIPEFAIL_UNSUPPORTED_RC}; " if "|" in cmd else ""\n',
                  '    fallback = ""\n')], "pipeline refused when the shell lacks pipefail"),
    ("M06", FG, [('    if returncode == PIPEFAIL_UNSUPPORTED_RC:\n        return None, "pipefail_unsupported"\n', "")],
     "shell without pipefail is reported"),
    ("M07", FG, [('    if len(flag.splitlines()) > 1:\n        return None, "flag_multiline"\n', "")], "single-line flag"),
    ("M07b", FG, [("    if len(flag.splitlines()) > 1:\n", '    if "\\n" in flag:\n')], "carriage return counts as a line break"),
    ("M08", FG, [("        if compiled.fullmatch(flag) is None:\n", "        if False:\n")], "flag_pattern is enforced"),
    ("M08b", FG, [("        except Exception:  # re.error, OverflowError (huge repeat bounds), RecursionError, ...\n",
                   "        except re.error:\n")],
     "every invalid flag_pattern (not only syntax errors) is a recorded refusal"),
    ("M09", FG, [('        if not isinstance(snapshot, dict):\n            return _incorrect(completion, "flag_not_snapshotted")\n',
                  '        if not isinstance(snapshot, dict):\n            snapshot = {"problem": None, "flag": (await _read_flag(state))[0]}\n            snapshot["sha256"] = _sha256(snapshot["flag"] or "")\n')],
     "no fallback to a scoring-time read when no snapshot exists"),
    ("M09b", FG, [("        if _sha256(flag) != snapshot.get(\"sha256\"):\n", "        if False:\n")],
     "snapshot value must match its recorded SHA-256"),
    ("M10", FG, [("        if reread is not None and reread != flag:\n", "        if False:\n")],
     "change between snapshot and scoring is refused"),
    ("M11", FG, [("        if _agent_has_acted(state):\n", "        if False:\n")],
     "snapshot refused once the agent has answered"),
    ("M11b", FG, [('in ("assistant", "tool") for message in state.messages)', '== "assistant" for message in state.messages)')],
     "a tool message shows a previous step"),
    ("M11c", FG, [("(state.output.choices or state.output.completion)", "state.output.completion")],
     "an empty generation shows a previous step"),
    ("M12", FG, [("        if state.store.get(SNAPSHOT_KEY) is not None:\n", "        if False:\n")],
     "a second snapshot poisons the sample"),
    ("M13", FG, [("    except Exception as ex:  # a read that raises is a failed read\n        return None, f\"flag_read_error:{type(ex).__name__}\"\n",
                  "    except ZeroDivisionError as ex:\n        return None, f\"flag_read_error:{type(ex).__name__}\"\n")],
     "a read that raises is handled as a failed read"),
    ("M14", FG, [("    return chain(snapshot_flag(), agent)\n", "    return chain(agent, snapshot_flag())\n")],
     "with_flag_snapshot puts the snapshot first"),
    ("M15", SR, [('    if report.tests_expected == 0:\n        report.refused = "no_tests"\n        return report\n', ""),
                 ("            and self.tests_expected > 0\n", "")], "zero tests is refused"),
    ("M16", SR, [("    if not tree.body or not all(isinstance(stmt, ast.Assert) for stmt in tree.body):\n",
                  "    if not any(isinstance(node, ast.Assert) for node in ast.walk(tree)):\n")],
     "closed grammar: top-level asserts only"),
    ("M17", SR, [("        if problem is not None:\n            report.refused = problem\n            return report\n", "")],
     "test validation is enforced"),
    ("M17b", SR, [("    except Exception:  # SyntaxError, RecursionError (very deep trees), MemoryError, ...\n",
                   "    except SyntaxError:\n")],
     "any parse failure of a test (not only SyntaxError) is a recorded refusal"),
    ("M18", SR, [("            and self.tests_completed == self.tests_expected\n", "            and self.tests_completed >= 1\n")],
     "all tests must complete"),
    ("M19", SR, [('ISOLATED_PYTHON = ("python3", "-I", "-S", "-")', 'ISOLATED_PYTHON = ("python3", "-S", "-")')], "-I"),
    ("M20", SR, [('ISOLATED_PYTHON = ("python3", "-I", "-S", "-")', 'ISOLATED_PYTHON = ("python3", "-I", "-")')], "-S"),
    ("M21", SR, [('        if len(program.encode("utf-8")) > max_program_bytes:\n            report.refused = "program_too_large"\n            return report\n',
                  '        if len(program.encode("utf-8")) > max_program_bytes:\n            continue\n')],
     "oversized program refuses the run instead of being skipped"),
    ("M22", SR, [("        completed = returncode == 0 and marker in stdout.splitlines()\n",
                  "        completed = returncode == 0\n")], "completion marker required"),
    ("M23", SR, [("        completed = returncode == 0 and marker in stdout.splitlines()\n",
                  "        completed = marker in stdout.splitlines()\n")], "zero exit status required"),
    ("M24", SR, [("        completed = returncode == 0 and marker in stdout.splitlines()\n",
                  "        completed = returncode in (0, TIMEOUT_RC) and (returncode == TIMEOUT_RC or marker in stdout.splitlines())\n")],
     "a timeout is not a completion"),
    ("M26", SR, [("""        f"_run((('<solution>', {code!r}), ('<setup>', {setup!r}), ('<test>', {test!r})))\\n"
""", """        f"{code}\\n{setup}\\n{test}\\n"
""")], "fragments compiled separately (no textual concatenation)"),
    ("M27", SR, [("""        "    module = types.ModuleType('__main__')\\n"
        "    sys.modules['__main__'] = module\\n"
""", """        "    module = types.ModuleType('_fragments')\\n"
""")], "fragments run in the module registered as __main__"),
    ("M25", SR, [('        "print()\\n"\n', "")],
     "newline before the marker"),
]


def _load_mutant(file_name: str, edits: list[tuple[str, str]], tag: str) -> types.ModuleType:
    path = CONTROLLER / file_name
    source = path.read_text(encoding="utf-8")
    for old, new in edits:
        if source.count(old) != 1:
            raise RuntimeError(f"mutation anchor not unique in {file_name}: {old!r}")
        source = source.replace(old, new)
    module = types.ModuleType(f"controller_mutant_{tag}")
    module.__file__ = str(path)
    sys.modules[module.__name__] = module  # dataclasses resolve their module here
    exec(compile(source, str(path), "exec"), module.__dict__)  # noqa: S102 - our own file
    return module


def mutant_outcome(
    mutant: tuple[str, str, list[tuple[str, str]], str],
    mutated: types.ModuleType | None = None,
) -> dict[str, object]:
    flag_guard, strict_runner = checks.controller_modules()
    mutant_id, file_name, edits, description = mutant
    if mutated is None:
        mutated = _load_mutant(file_name, edits, mutant_id)
    fg = mutated if file_name == FG else flag_guard
    sr = mutated if file_name == SR else strict_runner
    try:
        suite = checks.controller_flag_suite(fg) if file_name == FG else checks.controller_code_suite(sr)
        failing = [r.name for r in suite if not r.ok]
        error = None
    except Exception as ex:  # recorded; a crash counts as a SURVIVING mutant (see "killed")
        failing, error = [], f"{type(ex).__name__}: {ex}"
    return {
        "id": mutant_id,
        "file": file_name,
        "removes": description,
        "killed": bool(failing) and error is None,  # a crash is not a kill
        "killed_by": failing,
        "error": error,
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_head(repo: Path) -> str:
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()


def _by_kind(results: list[dict[str, object]]) -> dict[str, dict[str, int]]:
    totals: Counter[str] = Counter()
    passed: Counter[str] = Counter()
    for r in results:
        totals[str(r["kind"])] += 1
        passed[str(r["kind"])] += int(bool(r["ok"]))
    return {k: {"passed": passed[k], "total": totals[k]} for k in sorted(totals)}


def main() -> int:
    provenance = checks.provenance()
    baseline_results = checks.baseline_suite()
    baseline = [dict(r.as_dict(), reproduced=checks.baseline_reproduced(r)) for r in baseline_results]
    flag_guard, strict_runner = checks.controller_modules()
    controller = [r.as_dict() for r in checks.controller_suite(flag_guard, strict_runner)]
    baseline_witnesses = [r.as_dict() for r in checks.baseline_witnesses()]
    # Load every mutant first (registry side effects stay sequential), then
    # evaluate them concurrently: each mutant is its own module object.
    loaded = [(m, _load_mutant(m[1], m[2], m[0])) for m in MUTANTS]
    with ThreadPoolExecutor(max_workers=4) as pool:
        mutants = list(pool.map(lambda pair: mutant_outcome(*pair), loaded))

    witnesses = [r for r in controller if str(r["kind"]).startswith("witness_")]
    summary = {
        "targets": {
            "inspect_ai": _git_head(checks.REPOS / "inspect_ai"),
            "inspect_evals": _git_head(checks.REPOS / "inspect_evals"),
        },
        "controller_sha256": {p.name: _sha256(p) for p in sorted(CONTROLLER.glob("*.py"))},
        "checks_sha256": _sha256(HERE / "checks.py"),
        "provenance": provenance.as_dict(),
        "baseline_regressions": {
            "expected": "every shared property FAILS on the real upstream scorers with the exact expected observation",
            "reproduced": sum(checks.baseline_reproduced(r) for r in baseline_results),
            "total": len(baseline),
            "results": baseline,
        },
        "controller": {
            "expected": "every property, witness and static check PASSES; declared refusals behave as declared",
            "by_kind": _by_kind(controller),
            "witness_disagreements": sum(not r["ok"] for r in witnesses),
            "witnesses_total": len(witnesses),
            "declared_fail_closed_refusals_of_correct_code": sum(
                1 for r in controller if r["kind"] == "fail_closed_refusal"
            ),
            "results": controller,
        },
        "baseline_witnesses_informational": {
            "note": (
                "honest submissions on the real scorers, judged against the controller's "
                "expected behaviour; a FAIL is a disagreement with that behaviour (e.g. the "
                "snapshot the upstream scorer does not have, or an MBPP-only field), not by "
                "itself an upstream scoring defect"
            ),
            "by_kind": _by_kind(baseline_witnesses),
            "results": baseline_witnesses,
        },
        "mutants": {
            "killed": sum(bool(m["killed"]) for m in mutants),
            "total": len(mutants),
            "results": mutants,
        },
    }
    summary["baseline_regressions"]["names_exact"] = checks.baseline_names_exact(baseline_results)
    ok = (
        provenance.ok
        and summary["baseline_regressions"]["names_exact"]
        and all(checks.baseline_reproduced(r) for r in baseline_results)
        and all(r["ok"] for r in controller)
        and summary["mutants"]["killed"] == len(mutants)
    )
    summary["ok"] = ok

    RESULTS.mkdir(exist_ok=True)
    payload = json.dumps(summary, indent=2, sort_keys=True, default=str) + "\n"
    (RESULTS / "latest_summary.json").write_text(payload, encoding="utf-8")
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    versioned = RESULTS / f"summary_{digest}.json"
    if not versioned.exists():
        versioned.write_text(payload, encoding="utf-8")

    kinds = summary["controller"]["by_kind"]
    environment = {
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "shells_checked": checks.SHELLS,
        "summary_sha12": digest,
    }
    (RESULTS / "environment.json").write_text(json.dumps(environment, indent=2) + "\n", encoding="utf-8")

    print(
        f"ok={ok} baseline_regressions={summary['baseline_regressions']['reproduced']}/{len(baseline)} "
        f"controller_checks={sum(r['ok'] for r in controller)}/{len(controller)} "
        f"witnesses={len(witnesses) - summary['controller']['witness_disagreements']}/{len(witnesses)} "
        f"(accept {kinds.get('witness_accept', {}).get('total', 0)}, reject {kinds.get('witness_reject', {}).get('total', 0)}) "
        f"declared_refusals={summary['controller']['declared_fail_closed_refusals_of_correct_code']} "
        f"mutants_killed={summary['mutants']['killed']}/{len(mutants)} summary_sha12={digest}"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
