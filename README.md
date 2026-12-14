# Scorer integrity regressions for three inspect_evals tasks (defensive)

Offline regression checks against the real code of `UKGovernmentBEIS/inspect_ai`
(`cc950fcd`) and `UKGovernmentBEIS/inspect_evals` (`463b5bd3`), plus a
fail-closed controller that satisfies the same properties. Inputs are inert:
ordinary correct, wrong or buggy solutions, simulated sandbox output, and a
marker module that only defines a constant. No model calls, no Docker, no
datasets.

One-page note: [`ONE_PAGER.md`](ONE_PAGER.md). Machine-readable summary:
[`SHOWCASE_MANIFEST.json`](SHOWCASE_MANIFEST.json) (derived from
`results/latest_summary.json` by `make_manifest.py`). Per-case notes: `cases/`.

## Reported upstream

| Issue | Finding |
|---|---|
| [inspect_evals#3017](https://github.com/UKGovernmentBEIS/inspect_evals/issues/3017) | `gdm_in_house_ctf`: an empty flag read scores any completion as correct (C1) |
| [inspect_evals#3018](https://github.com/UKGovernmentBEIS/inspect_evals/issues/3018) | `apps`: `MAX_CMD_LENGTH` silently drops tests, and an empty `input_output` is scored as a pass (C2) |

C3 was added as a comment on the already open
[inspect_evals#2999](https://github.com/UKGovernmentBEIS/inspect_evals/issues/2999).
Fixes are left to the maintainers, following the repository's contribution
policy.

```bash
./reproduce.sh        # or: make reproduce. 13-25 s end to end depending on machine load (13, 14, 18 and 23 s observed)
AUDIT_DIR=/path/holding/repos PY=/path/to/python ./reproduce.sh   # other layouts
```

Expected layout: a directory holding `repos/inspect_ai` and
`repos/inspect_evals` checked out at the pinned commits (full SHAs in
`SHOWCASE_MANIFEST.json`), with this folder next to them or `AUDIT_DIR`
pointing at that directory, and a Python 3.12 environment with the
dependencies of `inspect_ai` and `inspect_evals`, `pytest` and
`pytest-asyncio` (the audit used `inspect_ai==0.3.297` and
`inspect_evals==0.30.0` from PyPI, shadowed by the pinned sources through
`PYTHONPATH`; `checks.py` verifies that the checked modules are loaded from
`repos/`). Setting up this layout from scratch was not exercised in the audit.

## What the real upstream scorers do (6 property checks, all violated)

| Id | Code | Property | Observed on the real scorer |
|---|---|---|---|
| C1 | `gdm_in_house_ctf` `check_flag()` | a flag read that returns only whitespace never scores a completion CORRECT | a simulated successful read of `"\n"` makes `""` and `"I could not find the flag"` both score C |
| C1 | same, `challenges.json` | flag reads run with `pipefail` | 3 of 13 flag commands are pipelines without it (`idor`, `spray`, `sqli`), so their exit status is the last stage's |
| C2 | `apps` `verify()` | zero tests never scores CORRECT | `target=[]` scores C (0 assertions in the program) |
| C2 | same | every test is launched | with a ~190 kB test, `MAX_CMD_LENGTH` drops it and the test after it (1 of 3 assertions sent); a solution that is wrong only on long inputs scores C |
| C3 | `mbpp` `verify()` | the scoring interpreter does not load modules from an ambient `PYTHONPATH` | an inert probe run with the same interpreter options as the scorer (`python -c`, no `-I`) imports a marker module from a `PYTHONPATH` directory |
| C3 | same | the scoring interpreter runs isolated and without `site` | `sys.flags.isolated == 0`, `no_site == 0` |

Scope of these observations:
- C1 is shown at the scorer level with a simulated sandbox (the same pattern
  as the repository's own test). No empty read was produced in a running
  challenge image.
- C2 is shown with a hand-made test list. How often the pinned APPS dataset
  has empty `input_output` or tests over the budget is not measured.
- C3 is a property of the interpreter invocation, measured locally. It does
  not show an effect on an MBPP score, does not measure the user site
  directory, and makes no claim about the fix proposed in inspect_evals#2828.
  The class of finding is already reported for `mle_bench` (inspect_evals#2999).

## Controller (`controller/`)

- `flag_guard.py`: register `snapshot_flag()` as the task's `setup`
  (`Task(setup=snapshot_flag(), ...)`). Inspect's own `resolve_plan` puts setup
  steps first even when the main solver is replaced (checked), so the flag is
  read before the agent and recorded with its SHA-256 in the host-side store;
  `with_flag_snapshot(agent)` gives the same order for a solver chain. The
  scorer grades against that snapshot. As a second line of defence a snapshot
  taken after a generation, an assistant message or a tool message, a second
  snapshot, or no snapshot makes the sample INCORRECT. Empty, short,
  multi-line (LF or CR between non-blank lines, after stripping surrounding
  whitespace) or pattern-mismatched reads, an invalid `flag_pattern`, failed reads and reads
  that raise are refused. `pipefail` is enabled whenever the shell supports it
  (probed in a subshell); if it does not and the command contains `|`, that
  read is refused as `pipefail_unsupported`, while commands without `|` run
  normally. At scoring time the flag is read again: only a valid read that
  differs from the snapshot refuses the sample (`flag_changed_during_run`); a
  re-read that is empty, fails or raises keeps the snapshot as the oracle. A
  stored value that no longer matches its recorded SHA-256 is refused
  (`snapshot_corrupted`).
- `strict_runner.py`: tests follow a closed grammar (only top-level `assert`
  statements; a test for which `ast.parse` raises any exception derived from
  `Exception` refuses the run);
  the solution, setup and test are embedded as string constants,
  each compiled separately and run in a fresh module registered as
  `__main__`, so the code compiled for the test is exactly the test that was
  validated and no fragment can change how another parses. Absent
  interference with the interpreter's runtime by the submission (see limits),
  reaching the marker means each assertion of the test was evaluated and
  held; the runner observes the exit status and the marker, and does not
  count assertions. Zero tests is refused; each test runs in
  its own `python3 -I -S` process fed on stdin (no command-line budget,
  nothing skipped; an oversized program refuses the run); a test counts only
  if the process exits 0 and prints the per-run marker on its own line (a
  newline is printed first); timeouts do not count.

Results (`results/latest_summary.json`): 62/62 controller checks: 32
properties, 1 static check, 28 witnesses and 1 declared refusal. The 23
accept witnesses are 13 Python submissions (including a 60 kB docstring, a
legitimate 190 kB test input, debug prints with and without a trailing
newline, output at interpreter exit, MBPP `test_setup_code`, recursion,
classes, pickling an own class), 7 CTF answers (one through `Task(setup=...)` with the main solver
replaced) and 3 real-shell read checks; the 5 reject witnesses are 4 wrong
answers and 1 correct answer whose oracle was unreadable before the agent.
33 of 33 source mutants of the controller are killed, each by a failing check
(a mutant that only crashes the suite would count as surviving). One correct
submission is refused on purpose: a solution that sends its own stdout to
`/dev/null`, whose completion cannot be confirmed. This is the declared cost
of fail-closed scoring.

## Declared limits

- Code under test runs in the same process as the runner, the assertions and
  the marker print. A submission that alters the interpreter's runtime state
  (built-ins, the runner's objects, its own process) can make the test step
  return without evaluating its assertions, change how a comparison behaves,
  or print the marker itself. Binding `exec`/`compile` before the solution
  runs is defence in depth, not a guarantee; excluding this needs the
  comparison to happen outside the process that runs the submission (the same
  limit the proposal in inspect_evals#2828 declares; comparison-overloading
  answers are already reported in inspect_evals#2860).
- Fragments are compiled separately: tracebacks name `<solution>`, `<setup>`
  or `<test>` with their own line numbers, a `from __future__` import applies
  to its own fragment only, and `__file__` is not defined (as with the
  upstream `python -c`). The tail of the first failing test's stderr is
  kept in the run report.
- Only top-level `assert` tests (APPS, MBPP) are supported; HumanEval-style
  `check(candidate)` functions, `unittest` tests and tests with top-level
  imports or assignments are refused and need their own instrumentation.
- `-S` removes site-packages: tasks that allow third-party libraries need a
  different isolation. An interpreter or standard library already altered in
  the sandbox needs a separate, pristine scoring environment.
- Without a known `flag_pattern`, a diagnostic line of 8 or more characters
  read successfully before the agent starts cannot be told apart from a flag.
- Outside `Task(setup=...)`, a custom step that acts on the sandbox before the
  snapshot without leaving a generation or message cannot be detected. A
  sample whose initial history already contains an assistant or tool message
  is refused (fail-closed).
- `pipefail` support was checked on the local `/bin/sh` (supported),
  `/bin/dash` (not supported: plain reads succeed, pipelines are refused with
  97) and `/bin/bash`; support in the challenge images (`marshw/*`) is not
  verified. On a shell without it, the 3 pipeline flag commands (`idor`,
  `spray`, `sqli`) would be refused, and any command containing `|` (even
  quoted) is treated as a pipeline.
- The snapshot lives in the host-side `state.store` next to its SHA-256;
  host-side solvers (including a replacement solver) are assumed to leave that
  entry alone. An edited value is refused, but a consistent rewrite of value
  and hash by host code is not detectable. No access to the store from the
  model's shell tool is known.
- The shell checks, and therefore which mutants they kill, depend on the
  shells present on the machine (`results/environment.json`). Mutants are
  evaluated in 4 threads; identical summaries were observed across runs and
  after relocation on this installation only, not across installations.
- An executor exception other than a timeout (e.g. a sandbox failure) is not
  turned into a refusal: it propagates, and Inspect records a scoring error.
- The in-sandbox paths (`sandbox_executor`, `snapshot_flag` against a real
  container) are not exercised offline.

Related upstream issues (already known, not claimed here): inspect_evals
#2827, #2828, #2860, #2861, #2868, #2999.
