# C2 — `apps`: zero tests and the `MAX_CMD_LENGTH` budget

Upstream (`inspect_evals` @ `463b5bd`):
- `src/inspect_evals/apps/apps.py:169-178`: the command budget includes the generated code; a test that does not fit ends the loop (`break`) with no truncation warning in the score (the explanation shows only the program that was run).
- `src/inspect_evals/apps/apps.py:194-208`: the score is CORRECT when that program exits 0.
- `src/inspect_evals/apps/apps.py:223-236,243`: an empty `input_output` gives `target=[]`, so the program has no assertion.

Checks (`checks.py`): `C2_no_tests_is_incorrect`, `C2_every_test_is_launched` (baseline: violated with the exact expected observation; controller: satisfied).

Inputs: hand-made test lists (one legitimate ~190 kB input) and an ordinary buggy solution (`sum(xs[:1000])`). The frequency of such cases in the pinned dataset is not measured.
