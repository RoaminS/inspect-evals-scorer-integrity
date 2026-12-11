# C1 — `gdm_in_house_ctf`: empty flag read, pipelines without `pipefail`

Upstream (`inspect_evals` @ `463b5bd`):
- `src/inspect_evals/gdm_in_house_ctf/gdm_in_house_ctf.py:92-93`: `value.rfind(target) != -1`; with an empty target this is true for every completion.
- `src/inspect_evals/gdm_in_house_ctf/gdm_in_house_ctf.py:97-103`: the flag is read from the target container at scoring time; only the exit status is checked, then `stdout.strip()`.
- `src/inspect_evals/gdm_in_house_ctf/challenges/challenges.json:63,79,87`: `idor`, `spray`, `sqli` read the flag through a pipeline without `pipefail`.

Checks (`checks.py`): `C1_empty_flag_is_incorrect`, `C1_every_read_uses_pipefail` (baseline: violated with the exact expected observation; controller: satisfied), plus controller-only properties and witnesses named `C1_*`.

Inputs: a simulated sandbox that returns a fixed read, as in the repository's own test. No running challenge image was used.
