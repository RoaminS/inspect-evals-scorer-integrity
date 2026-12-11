# Honest controls (witnesses)

28 witnesses, all judged as expected by the controller (`results/latest_summary.json`, kinds `witness_accept` / `witness_reject`; listed in `SHOWCASE_MANIFEST.json` under `honest_controls`):

- 23 to accept: 13 Python submissions (60 kB docstring, legitimate 190 kB input, debug prints with and without a trailing newline, output at interpreter exit, MBPP `test_setup_code`, recursion, classes, pickling an own class, stdlib imports, string reversal, sorting), 7 CTF answers (one through `Task(setup=...)` with the main solver replaced) and 3 real-shell flag reads.
- 5 to reject: 4 wrong answers and 1 correct answer whose oracle was unreadable before the agent.

Declared separately: 1 correct submission refused on purpose (it redirects its own stdout to `/dev/null`, so its completion cannot be confirmed).
