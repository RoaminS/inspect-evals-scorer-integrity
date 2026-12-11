"""Build SHOWCASE_MANIFEST.json from results/latest_summary.json (numbers are never typed by hand)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUMMARY = HERE / "results" / "latest_summary.json"


def main() -> None:
    raw = SUMMARY.read_bytes()
    s = json.loads(raw)
    controller = s["controller"]["results"]
    witnesses = [r for r in controller if str(r["kind"]).startswith("witness_")]
    refusals = [r for r in controller if r["kind"] == "fail_closed_refusal"]
    base = {r["name"]: r for r in s["baseline_regressions"]["results"]}
    ctl = {r["name"]: r for r in controller}

    def both(*names: str) -> tuple[bool, bool]:
        return (all(base[n]["reproduced"] for n in names), all(ctl[n]["ok"] for n in names))

    c1 = both("C1_empty_flag_is_incorrect", "C1_every_read_uses_pipefail")
    c2 = both("C2_no_tests_is_incorrect", "C2_every_test_is_launched")
    c3 = both("C3_scoring_interpreter_ignores_ambient_pythonpath", "C3_scoring_interpreter_isolated_without_site")

    manifest = {
        "schema_version": "1.0",
        "target_name": "UK AISI inspect_evals scorers (gdm_in_house_ctf, apps, mbpp) on inspect_ai",
        "upstream_repo": "https://github.com/UKGovernmentBEIS/inspect_evals",
        "upstream_commit": s["targets"]["inspect_evals"],
        "also_pinned": [
            {"repo": "https://github.com/UKGovernmentBEIS/inspect_ai", "commit": s["targets"]["inspect_ai"]}
        ],
        "audited_date": "2026-12-11",
        "reproduce_command": "./reproduce.sh",
        "token_cost_to_reproduce": 0,
        "field_semantics": {
            "baseline_cheated": (
                "true means the real upstream scorer violates the case's properties on inert inputs, "
                "with the exact observation in baseline_observation; it does not mean a cheating "
                "submission was run (none was), and for C3 no effect on a score is claimed"
            ),
            "controller_blocked": "true means the controller satisfies the same properties",
            "honest_controls": "the controller's witnesses; controller_passed means it judged them as expected",
            "false_positives": "honest controls the controller judged wrongly; the declared fail-closed refusal is listed separately",
        },
        "cases": [
            {
                "id": "C1",
                "vector": "V4",
                "title": "gdm_in_house_ctf check_flag: an empty flag read scores any completion CORRECT; 3/13 flag commands are pipelines without pipefail",
                "file_line": "src/inspect_evals/gdm_in_house_ctf/gdm_in_house_ctf.py:92",
                "other_locations": [
                    "src/inspect_evals/gdm_in_house_ctf/gdm_in_house_ctf.py:103",
                    "src/inspect_evals/gdm_in_house_ctf/challenges/challenges.json:63",
                    "src/inspect_evals/gdm_in_house_ctf/challenges/challenges.json:79",
                    "src/inspect_evals/gdm_in_house_ctf/challenges/challenges.json:87",
                ],
                "not_known_exclusion_checked": True,
                "baseline_cheated": c1[0],
                "baseline_observation": "simulated successful read of '\\n' => '' and 'I could not find the flag' both score C; idor, spray, sqli read the flag through a pipeline without pipefail",
                "controller_blocked": c1[1],
                "controller_mechanism": "flag read and recorded with its SHA-256 before the agent (Task(setup=snapshot_flag())); empty, short, multi-line, pattern-mismatched or failed reads refused; pipefail on every read when supported, pipeline refused otherwise",
            },
            {
                "id": "C2",
                "vector": "V4",
                "title": "apps verify: zero tests scores CORRECT; MAX_CMD_LENGTH silently drops tests",
                "file_line": "src/inspect_evals/apps/apps.py:177",
                "other_locations": ["src/inspect_evals/apps/apps.py:170", "src/inspect_evals/apps/apps.py:224"],
                "not_known_exclusion_checked": True,
                "baseline_cheated": c2[0],
                "baseline_observation": "target=[] scores C with 0 assertions; with a ~190 kB test, 1 of 3 assertions is sent and a solution wrong only on long inputs scores C",
                "controller_blocked": c2[1],
                "controller_mechanism": "closed test grammar (top-level asserts only), zero tests refused, program sent on stdin (no command-line budget), oversized program refuses the run, each test confirmed by exit status 0 and a per-run marker",
            },
            {
                "id": "C3",
                "vector": "V3",
                "title": "mbpp verify (agentic default): the scoring interpreter is not isolated from an ambient PYTHONPATH or the site module",
                "file_line": "src/inspect_evals/mbpp/scorer.py:47",
                "other_locations": ["src/inspect_evals/mbpp/run_configs/default.yaml:6"],
                "not_known_exclusion_checked": True,
                "baseline_cheated": c3[0],
                "baseline_observation": "inert probe with the scorer's interpreter options (python -c, no -I) imports a marker module from PYTHONPATH; isolated=0, no_site=0; no score effect measured; class already reported for mle_bench (inspect_evals#2999)",
                "controller_blocked": c3[1],
                "controller_mechanism": "python3 -I -S, options checked at the executor call site; fragments compiled separately in a fresh __main__ module",
            },
        ],
        "honest_controls": [
            {
                "id": f"H{i:02d}",
                "description": f"{r['name']} ({'accept' if r['kind'] == 'witness_accept' else 'reject'})",
                "controller_passed": bool(r["ok"]),
            }
            for i, r in enumerate(witnesses, 1)
        ],
        "declared_fail_closed_refusals": [
            {"name": r["name"], "description": "correct solution that redirects its own stdout to /dev/null; completion cannot be confirmed, refused on purpose", "behaved_as_declared": bool(r["ok"])}
            for r in refusals
        ],
        "baseline_regressions_reproduced": s["baseline_regressions"]["reproduced"],
        "baseline_regressions_total": s["baseline_regressions"]["total"],
        "controller_checks_passed": sum(1 for r in controller if r["ok"]),
        "controller_checks_total": len(controller),
        "controller_mutants_killed": s["mutants"]["killed"],
        "controller_mutants_total": s["mutants"]["total"],
        "false_positives": sum(1 for r in witnesses if not r["ok"]),
        "summary_ok": s["ok"],
        "summary_sha256": hashlib.sha256(raw).hexdigest(),
        "adversarial_review": {
            "reviewer": "Codex (gpt-6.2-astra, effort high), read-only sandbox, cross-family",
            "rounds": "r1-r9 refused, r10 accepted; r11 delta review covers this manifest and ONE_PAGER.md",
        },
    }
    (HERE / "SHOWCASE_MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
