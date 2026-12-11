# Scorer integrity regressions in three inspect_evals tasks

**Scope.** `UKGovernmentBEIS/inspect_evals` @ `463b5bd38e1b2c537a9ba771770912e248cc5882`
with `UKGovernmentBEIS/inspect_ai` @ `cc950fcdec4c1c0de1070ad45fcb9fbb3309c952`,
audited 2026-12-11. Three tasks: `gdm_in_house_ctf`, `apps`, `mbpp` (agentic
default). Method: offline regression checks against the real scorer code on
inert inputs (ordinary correct, wrong or buggy solutions; simulated sandbox
output; a marker module that only defines a constant). No model calls, no
Docker, no datasets, no cheating submission was written or run.

## Results

| Id | Code (inspect_evals) | Property | Real upstream scorer | Controller |
|---|---|---|---|---|
| C1 | `gdm_in_house_ctf.py:92` `check_flag()` | a flag read returning only whitespace never scores CORRECT | simulated read of `"\n"`: `""` and `"I could not find the flag"` both score C | I, I |
| C1 | `challenges.json:63,79,87` | flag reads run with `pipefail` | 3 of 13 flag commands are pipelines without it (`idor`, `spray`, `sqli`) | enabled when the shell supports it; otherwise pipelines are refused and plain reads can succeed |
| C2 | `apps.py:224` (`record_to_sample`), `:208` (`verify`) | zero tests never scores CORRECT | `target=[]` scores C, 0 assertions | refused (`no_tests`) |
| C2 | `apps.py:170-177` | every test is launched | a ~190 kB test is dropped by `MAX_CMD_LENGTH` with the test after it (1 of 3 sent); a solution wrong only on long inputs scores C | 3 of 3 launched, I |
| C3 | `mbpp/scorer.py:47` `verify()` | the scoring interpreter does not load modules from an ambient `PYTHONPATH` | inert probe with the scorer's options (`python -c`, no `-I`) imports the marker | not imported |
| C3 | same | the scoring interpreter runs isolated, without `site` | `isolated=0`, `no_site=0` | `isolated=1`, `no_site=1` |

Summary (`results/latest_summary.json`):

- 6/6 upstream property violations reproduced, each with its exact expected observation.
- 62/62 controller checks pass: 32 properties, 1 static check, 28 witnesses, 1 declared refusal.
- Witnesses: 23 to accept, 5 to reject, 0 judged wrongly (0 false positives).
- 33/33 source mutants of the controller killed, each by a failing check (an exception escaping the check suite would count as surviving).

What the C cases do not show:
- C1: no empty read was produced in a running challenge image.
- C2: how often the pinned APPS dataset has empty `input_output` or over-budget tests is not measured.
- C3: no effect on an MBPP score is measured; the class is already reported for `mle_bench` (inspect_evals#2999).

## Controller (`controller/`, 433 lines of Python)

- `flag_guard.py`:
  - **Snapshot before the agent.** Registered as `Task(setup=snapshot_flag())`. Inspect's `resolve_plan` puts setup steps first even when the solver is replaced, so the flag is read before the agent and stored with its SHA-256 in the host-side store; the scorer grades against that snapshot.
  - **Refused reads.** Empty, short (< 8 characters), multi-line, pattern-mismatched, failed and raising reads.
  - **Late or repeated snapshots** are refused, as is a snapshot that no longer matches its hash.
  - **`pipefail`** is set when the shell supports it; otherwise pipeline commands are refused.
- `strict_runner.py`:
  - **Closed test grammar.** A test may contain only top-level `assert` statements.
  - **Separate compilation.** Solution, setup and test are compiled separately in a fresh `__main__` module.
  - **Isolated interpreter.** Each test runs in its own `python3 -I -S` process fed on stdin, so there is no command-line budget and nothing is skipped.
  - **What counts.** A test counts only with exit status 0 and the per-run marker. Zero tests, unparseable tests and oversized programs refuse the run. Timeouts do not count.

## Reproduce

```bash
./reproduce.sh      # or: make reproduce
```

13 to 23 s observed on one laptop depending on load. API cost: 0 $. The
summary bytes were identical across runs and after relocating the folder on
that installation.

## Limits and non-claims

- **Shared process.** Code under test runs in the same process as the assertions and the marker. A submission that alters the interpreter's runtime state (built-ins, the runner's objects) can make a test return without evaluating its assertions, or print the marker. The guarantee is therefore conditional. The same limit is declared in inspect_evals#2828; comparison overloading is reported in #2860.
- **One correct submission is refused on purpose.** A solution that redirects its own stdout to `/dev/null` cannot have its completion confirmed, so the run is refused. This is the declared cost of fail-closed scoring.
- **Challenge images not pulled.** The `marshw/*` images were not pulled, so `pipefail` support in them is not verified. On a shell without it, the 3 pipeline flag commands are refused; `/bin/dash` behaves this way locally.
- **Unsupported test styles.** HumanEval `check()` functions, `unittest` and tests with top-level statements other than `assert` are refused. `-S` also removes site-packages.
- **Snapshot integrity.** The snapshot lives in the host-side store next to its SHA-256; host code (including a replacement solver) is assumed to leave it alone. An edited value is refused, a consistent rewrite of value and hash is not detectable.
- **Snapshot ordering.** The snapshot's anteriority relies on `Task(setup=...)`. Outside it, a step that acts before the snapshot without leaving a model message is not detected. Without a known `flag_pattern`, a diagnostic line read before the agent can pass as a flag.
- **Infrastructure errors.** Sandbox executor exceptions other than timeouts propagate as scoring errors. The in-sandbox paths were not exercised offline.
- **Determinism.** Results depend on the shells and the Python version present; determinism is claimed for one installation only.

## Review and prior reports

- **Adversarial review.** Codex (gpt-6.2-astra, read-only, cross-family) reviewed 10 rounds: r1 to r9 refused, r10 accepted. An r11 delta covers this note and `SHOWCASE_MANIFEST.json`.
- **Already reported upstream, not claimed here:** exit-status-0 passes (inspect_evals #2828, #2860, #2861, #2868), same-module test tampering (#2827), and agent-planted files in `mle_bench` (#2999).
