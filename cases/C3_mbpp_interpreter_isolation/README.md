# C3 — `mbpp` (agentic default): scoring interpreter isolation

Upstream (`inspect_evals` @ `463b5bd`):
- `src/inspect_evals/mbpp/scorer.py:46-49`: tests run with `python -c <code>` (no `-I`, no `-S`).
- `src/inspect_evals/mbpp/run_configs/default.yaml:6`: `agentic: true` is the default configuration.

Checks (`checks.py`): `C3_scoring_interpreter_ignores_ambient_pythonpath`, `C3_scoring_interpreter_isolated_without_site`.

Input: an inert probe run with the scorer's interpreter options while `PYTHONPATH` points at a temporary directory holding `marker_probe.py` (`VALUE = 1`); the directory is removed afterwards.

Scope: a property of the interpreter invocation, measured locally. No effect on an MBPP score is measured; the user site directory is not measured; nothing is claimed about the fix proposed in inspect_evals#2828. The class is already reported for `mle_bench` (inspect_evals#2999).
