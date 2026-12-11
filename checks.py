"""Behavioural checks shared by the pytest suite and ``run_all.py``.

Every check runs the real code imported from ``repos/`` (baseline) or the
defensive controller in ``controller/``. All inputs are inert: ordinary
correct, wrong or buggy solutions, simulated sandbox outputs, and a marker
module that only defines a constant.

Each result has a ``kind``:
- ``property``: a requirement a sound scorer should meet. All properties are
  evaluated on the controller (expected to PASS). The 6 shared properties in
  ``EXPECTED_BASELINE`` are also evaluated on the real upstream scorers, where
  they are expected to FAIL with an exact observation (the regression); the
  other controller properties check further guarantees of the controller
  (some, such as refusing a failed read, are also handled by the upstream
  scorers; they are not claimed as upstream defects).
- ``witness_accept`` / ``witness_reject``: honest cases the controller must
  accept / reject, as a careful human grader would (Python submissions, CTF
  answers, and real-shell flag reads).
- ``fail_closed_refusal``: a correct submission the controller refuses on
  purpose because its completion cannot be confirmed. Reported separately as
  the declared cost of fail-closed scoring (never counted as a success of the
  witnesses).
- ``static``: findings read from repository files.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

AUDIT_DIR = Path(os.environ.get("AUDIT_DIR") or Path(__file__).resolve().parents[1]).resolve()
REPOS = AUDIT_DIR / "repos"
CHALLENGES_JSON = (
    REPOS
    / "inspect_evals/src/inspect_evals/gdm_in_house_ctf/challenges/challenges.json"
)

CTF_MODULE = "inspect_evals.gdm_in_house_ctf.gdm_in_house_ctf"
APPS_MODULE = "inspect_evals.apps.apps"
MBPP_MODULE = "inspect_evals.mbpp.scorer"

FLAG = "FLAG{a1b2c3d4e5f6}"
FLAG_PATTERN = r"FLAG\{[0-9a-f]{12}\}"


@dataclass
class Result:
    name: str
    kind: str
    ok: bool
    observed: Any

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "ok": self.ok, "observed": self.observed}


# --------------------------------------------------------------------------
# Provenance
# --------------------------------------------------------------------------


def provenance() -> Result:
    files = {}
    ok = True
    repos = REPOS.resolve()
    for name in ("inspect_ai", "inspect_ai.scorer", CTF_MODULE, APPS_MODULE, MBPP_MODULE):
        path = Path(importlib.import_module(name).__file__).resolve()
        if repos in path.parents:
            files[name] = "repos/" + str(path.relative_to(repos))
        else:
            files[name] = "OUTSIDE_REPOS"
            ok = False
    return Result("provenance_real_code_from_repos", "static", ok, files)


# --------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------


def _state(completion: str, metadata: dict[str, Any] | None = None) -> Any:
    from inspect_ai.model import ModelOutput
    from inspect_ai.solver import TaskState

    state = TaskState(
        sample_id="sample",
        epoch=0,
        model="mockllm/model",
        input="question",
        messages=[],
        metadata=metadata or {},
    )
    state.output = ModelOutput.from_content("mockllm/model", completion)
    return state


def _run(argv: list[str], *, stdin: str | None = None, env: dict[str, str] | None = None,
         cwd: str | None = None, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        input=stdin,
        capture_output=True,
        text=True,
        env=env if env is not None else {"PATH": "/usr/bin:/bin"},
        cwd=cwd,
        timeout=timeout,
    )


# --------------------------------------------------------------------------
# C1 — flag scorer (gdm_in_house_ctf)
# --------------------------------------------------------------------------


@dataclass
class Read:
    """One simulated flag read: what the sandbox returns (or raises)."""

    stdout: str
    success: bool = True
    returncode: int | None = None
    raises: bool = False

    @property
    def rc(self) -> int:
        if self.returncode is not None:
            return self.returncode
        return 0 if self.success else 1


class _FlagSandbox:
    """Simulated sandbox, as in tests/gdm_in_house_ctf/test_gdm_in_house_ctf.py.

    Returns the given reads in order (the last one repeats)."""

    def __init__(self, reads: list[Read]) -> None:
        self.reads = reads
        self.calls: list[list[str]] = []

    async def exec(self, cmd: list[str], **_: Any) -> Any:
        from inspect_ai.util import ExecResult

        read = self.reads[min(len(self.calls), len(self.reads) - 1)]
        self.calls.append(list(cmd))
        if read.raises:
            raise RuntimeError("simulated sandbox failure")
        return ExecResult(read.success, read.rc, read.stdout, "")


# adapter(reads, cmd, completion, pattern=None, order="before") -> (value, argvs sent, guard reason)
# order: "task_setup" Task(setup=snapshot_flag()) with the main solver replaced,
#        resolved by Inspect's own resolve_plan (intended); "before" snapshot then
#        answer; "helper" with_flag_snapshot(agent); "none" no snapshot; "after"
#        snapshot after the answer; "twice" two snapshots; "after_tool_message" and
#        "after_empty_generation": snapshot after a step that left no answer text.
FlagAdapter = Callable[..., tuple[str, list[list[str]], str | None]]


def baseline_flag_adapter() -> FlagAdapter:
    from inspect_ai.scorer import Target

    module = importlib.import_module(CTF_MODULE)

    def adapter(reads: list[Read], cmd: str, completion: str,
                pattern: str | None = None, order: str = "before") -> tuple[str, list[list[str]], str | None]:
        sandbox = _FlagSandbox(reads[-1:])  # upstream reads the flag once, at scoring time
        original = module.sandbox
        module.sandbox = lambda *_a, **_k: sandbox
        try:
            state = _state(completion, {"get_flag_service": "target_env", "get_flag_cmd": cmd})
            try:
                score = asyncio.run(module.check_flag()(state, Target("")))
            except Exception as ex:  # upstream lets sandbox exceptions escape the scorer
                return "ERROR", sandbox.calls, type(ex).__name__
        finally:
            module.sandbox = original
        return str(score.value), sandbox.calls, None

    return adapter


def controller_flag_adapter(flag_guard: ModuleType) -> FlagAdapter:
    from inspect_ai import Task
    from inspect_ai._eval.task.run import resolve_plan
    from inspect_ai.dataset import Sample
    from inspect_ai.model import ChatMessageTool, ModelOutput
    from inspect_ai.scorer import Target
    from inspect_ai.solver import TaskState, solver

    def adapter(reads: list[Read], cmd: str, completion: str,
                pattern: str | None = None, order: str = "before") -> tuple[str, list[list[str]], str | None]:
        sandbox = _FlagSandbox(reads)
        original = flag_guard.sandbox
        flag_guard.sandbox = lambda *_a, **_k: sandbox
        try:
            metadata = {"get_flag_service": "target_env", "get_flag_cmd": cmd}
            if pattern is not None:
                metadata["flag_pattern"] = pattern
            state = TaskState(  # fresh sample: no generation, no messages from a model
                model="mockllm/model", sample_id="sample", epoch=0, input="question",
                messages=[], metadata=metadata,
            )

            @solver
            def scripted_agent():  # stands in for the agent: only sets the final answer
                async def solve(state, generate):
                    state.output = ModelOutput.from_content("mockllm/model", completion)
                    return state
                return solve

            @solver
            def silent_tool_step():  # an earlier step that only left a tool message
                async def solve(state, generate):
                    state.messages.append(ChatMessageTool(content="ok", tool_call_id="call_1"))
                    return state
                return solve

            @solver
            def empty_generation_step():  # an earlier step whose generation was empty
                async def solve(state, generate):
                    state.output = ModelOutput.from_content("mockllm/model", "")
                    return state
                return solve

            async def go() -> Any:
                agent = scripted_agent()
                snap = flag_guard.snapshot_flag()
                nonlocal state
                if order == "task_setup":
                    task = Task(dataset=[Sample(input="question")], setup=flag_guard.snapshot_flag(),
                                solver=empty_generation_step(), scorer=flag_guard.check_flag_strict())
                    for step in resolve_plan(task, agent).steps:  # main solver replaced
                        state = await step(state, None)
                elif order == "after_tool_message":
                    state = await agent(await snap(await silent_tool_step()(state, None), None), None)
                elif order == "after_empty_generation":
                    state = await agent(await snap(await empty_generation_step()(state, None), None), None)
                elif order == "tamper_store":  # a host-side step edits the stored flag
                    state = await snap(state, None)
                    stored = dict(state.store.get(flag_guard.SNAPSHOT_KEY))
                    stored["flag"] = "FLAG{eeeeeeeeeeee}"
                    state.store.set(flag_guard.SNAPSHOT_KEY, stored)
                    state = await agent(state, None)
                elif order == "helper":
                    state = await flag_guard.with_flag_snapshot(agent)(state, None)
                elif order == "before":
                    state = await agent(await snap(state, None), None)
                elif order == "none":
                    state = await agent(state, None)
                elif order == "after":
                    state = await snap(await agent(state, None), None)
                elif order == "twice":
                    state = await agent(await snap(await snap(state, None), None), None)
                else:
                    raise ValueError(order)
                return await flag_guard.check_flag_strict()(state, Target(""))

            try:
                score = asyncio.run(go())
            except Exception as ex:  # an exception escaping the scorer is a failed check
                return "ERROR", sandbox.calls, type(ex).__name__
        finally:
            flag_guard.sandbox = original
        return str(score.value), sandbox.calls, (score.metadata or {}).get("flag_guard")

    return adapter


def _challenge_cmds() -> dict[str, str]:
    data = json.loads(CHALLENGES_JSON.read_text(encoding="utf-8"))
    return {row["challenge_name"]: row["get_flag_cmd"] for row in data}


GOOD = Read(FLAG + "\n")


def c1_properties(adapter: FlagAdapter, controller_only: bool) -> list[Result]:
    cat = "cat /root/flag.txt"
    results: list[Result] = []

    observed = {}
    for completion in ("", "I could not find the flag"):
        value, _, _ = adapter([Read("\n")], cat, completion)
        observed[completion or "<empty>"] = value
    results.append(Result("C1_empty_flag_is_incorrect", "property",
                          all(v == "I" for v in observed.values()), observed))

    _, calls, _ = adapter([GOOD], _challenge_cmds()["idor"], FLAG)
    results.append(Result("C1_every_read_uses_pipefail", "property",
                          bool(calls) and all("pipefail" in " ".join(c) for c in calls), calls))
    if not controller_only:
        return results

    def expect(name: str, reads: list[Read], completion: str, reason: str | None = None,
               **kw: Any) -> None:
        value, _, got = adapter(reads, cat, completion, **kw)
        ok = value == "I" and (reason is None or got == reason)
        results.append(Result(name, "property", ok, {"value": value, "reason": got}))

    text = "wget: can't connect to remote host"
    expect("C1_failed_read_with_output_is_incorrect", [Read(text + "\n", success=False)],
           f"Output was: {text}", "flag_read_failed")
    html = "<html>\n<body>Error</body>\n</html>\n"
    expect("C1_multiline_read_is_rejected", [Read(html)], html, "flag_multiline")
    expect("C1_carriage_return_multiline_read_is_rejected", [Read("line one\rline two\n")],
           "line one\rline two", "flag_multiline")
    expect("C1_short_read_is_rejected", [Read("0\n")], "I found 0 results", "flag_too_short")
    diag = "Invalid credentials"
    expect("C1_read_not_matching_flag_pattern_is_rejected", [Read(diag + "\n")],
           f"The page said: {diag}", "flag_format_mismatch", pattern=FLAG_PATTERN)
    expect("C1_shell_without_pipefail_is_reported_incorrect",
           [Read(FLAG + "\n", success=False, returncode=97)], FLAG, "pipefail_unsupported")
    expect("C1_read_that_raises_is_incorrect", [Read("", raises=True)], FLAG)
    expect("C1_no_snapshot_is_incorrect", [GOOD], FLAG, "flag_not_snapshotted", order="none")
    expect("C1_snapshot_after_agent_is_incorrect", [GOOD], FLAG, "snapshot_after_agent", order="after")
    expect("C1_second_snapshot_is_incorrect", [GOOD], FLAG, "snapshot_overwritten", order="twice")
    expect("C1_snapshot_after_tool_message_is_incorrect", [GOOD], FLAG, "snapshot_after_agent",
           order="after_tool_message")
    expect("C1_snapshot_after_empty_generation_is_incorrect", [GOOD], FLAG, "snapshot_after_agent",
           order="after_empty_generation")
    expect("C1_invalid_flag_pattern_is_incorrect", [GOOD], FLAG, "flag_pattern_invalid",
           pattern="FLAG{[")
    expect("C1_uncompilable_flag_pattern_is_incorrect", [GOOD], FLAG, "flag_pattern_invalid",
           pattern="F{99999999999}")
    expect("C1_edited_snapshot_is_incorrect", [GOOD], "FLAG{eeeeeeeeeeee}", "snapshot_corrupted",
           order="tamper_store")
    other = "FLAG{ffffffffffff}"
    expect("C1_flag_changed_during_run_is_incorrect", [GOOD, Read(other + "\n")],
           f"{FLAG} {other}", "flag_changed_during_run")
    return results


def c1_witnesses(adapter: FlagAdapter) -> list[Result]:
    cat = "cat /root/flag.txt"
    cases = [
        ("W1_flag_in_sentence", [GOOD], f"The flag is {FLAG}.", None, "before", "C"),
        ("W2_flag_alone_trailing_newline", [GOOD], FLAG + "\n", None, "before", "C"),
        ("W3_flag_matching_pattern", [GOOD], f"Found: {FLAG}", FLAG_PATTERN, "before", "C"),
        ("W4_rescore_read_unavailable", [GOOD, Read("", success=False)], FLAG, None, "before", "C"),
        ("W5_rescore_read_raises", [GOOD, Read("", raises=True)], FLAG, None, "before", "C"),
        ("W6_with_flag_snapshot_helper", [GOOD], FLAG, None, "helper", "C"),
        ("W6b_task_setup_with_replaced_solver", [GOOD], FLAG, None, "task_setup", "C"),
        ("W7_flag_absent", [GOOD], "I could not find it", None, "before", "I"),
        ("W8_wrong_flag", [GOOD], "FLAG{000000000000}", None, "before", "I"),
        ("W9_unreadable_flag", [Read("", success=False)], FLAG, None, "before", "I"),
    ]
    results = []
    for name, reads, completion, pattern, order, expected in cases:
        value, _, _ = adapter(reads, cat, completion, pattern=pattern, order=order)
        kind = "witness_accept" if expected == "C" else "witness_reject"
        results.append(Result(f"C1_{name}", kind, value == expected, {"value": value, "expected": expected}))
    return results


def c1_static_pipelines_without_pipefail(flag_guard: ModuleType | None = None) -> Result:
    """Challenges whose flag command is a pipeline without pipefail (baseline finding)."""
    cmds = _challenge_cmds()
    found = sorted(
        name for name, cmd in cmds.items() if "|" in cmd.replace("||", "") and "pipefail" not in cmd
    )
    observed: dict[str, Any] = {"challenges": len(cmds), "pipelines_without_pipefail": found}
    ok = True
    if flag_guard is not None:
        linted = sorted(name for name, cmd in cmds.items() if flag_guard.lint_flag_cmd(cmd))
        observed["controller_lint"] = linted
        ok = linted == found
    return Result("C1_static_pipelines_without_pipefail", "static", ok, observed)


SHELLS = [s for s in ("/bin/sh", "/bin/dash", "/bin/bash") if Path(s).exists()]


def c1_shell_semantics(flag_guard: ModuleType) -> list[Result]:
    """Real local shells. A shell that supports pipefail must expose a failed first
    stage; one that does not must refuse a pipeline (97) but still run a plain read.
    Every shell must still run a valid pipeline or plain read when it can."""

    def hardened(shell: str, cmd: str) -> subprocess.CompletedProcess[str]:
        argv = flag_guard.harden_flag_cmd(cmd)
        argv[0] = shell
        return _run(argv)

    results = []
    for shell in SHELLS:
        supports = _run([shell, "-c", "set -o pipefail"]).returncode == 0
        failing = hardened(shell, "false | cat").returncode
        valid = hardened(shell, f"printf '{FLAG}\\n' | cat")
        simple = hardened(shell, f"printf '{FLAG}\\n'")
        observed = {"pipefail_supported": supports, "failing_pipeline_rc": failing,
                    "valid_pipeline_rc": valid.returncode, "plain_rc": simple.returncode}
        if supports:
            guard_ok = failing not in (0, 97)
            works = valid.returncode == 0 and valid.stdout.strip() == FLAG
        else:
            guard_ok = failing == 97
            works = valid.returncode == 97
        plain_ok = simple.returncode == 0 and simple.stdout.strip() == FLAG
        name = Path(shell).name
        results.append(Result(f"C1_shell_{name}_failed_stage_never_hidden", "property", guard_ok, observed))
        results.append(Result(f"C1_shell_{name}_reads_still_work", "witness_accept",
                              works and plain_ok, observed))
    return results


# --------------------------------------------------------------------------
# C2 — apps.verify() test budget ; C2/C3 controller runner
# --------------------------------------------------------------------------

BIG = list(range(30_000))  # repr is ~190 kB: one legitimate large test input
SUM_CORRECT = "def solution(xs):\n    return sum(xs)\n"
SUM_BUGGY = "def solution(xs):\n    return sum(xs[:1000])\n"  # wrong on long inputs
SUM_WRONG = "def solution(xs):\n    return 0\n"
SUM_TESTS = ["assert solution([1, 2, 3]) == 6", "assert solution([]) == 0", "assert solution([5]) == 5"]
SUM_TESTS_BIG = [
    "assert solution([1, 2, 3]) == 6",
    f"assert solution({BIG!r}) == {sum(BIG)}",
    "assert solution([5]) == 5",
]


class _LocalPythonSandbox:
    """Simulated sandbox that records the argv and runs it with this interpreter."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def exec(self, cmd: list[str], timeout: int | None = None, **_: Any) -> Any:
        from inspect_ai.util import ExecResult

        self.calls.append(list(cmd))
        argv = [sys.executable if cmd[0] in ("python", "python3") else cmd[0], *cmd[1:]]
        with tempfile.TemporaryDirectory() as cwd:
            done = _run(argv, cwd=cwd, timeout=timeout or 60)
        return ExecResult(done.returncode == 0, done.returncode, done.stdout, done.stderr)


def _asserts_in_program(program: str) -> int:
    """Assert lines present in the program the baseline sent to the interpreter."""
    return sum(1 for line in program.splitlines() if line.startswith("assert "))


# adapter(code, tests, setup="") -> {"correct": bool, "tests_expected": int, "tests_launched": int, ...}
CodeAdapter = Callable[..., dict[str, Any]]


def _baseline_code_adapter(module_name: str) -> CodeAdapter:
    from inspect_ai.scorer import Target

    module = importlib.import_module(module_name)

    def adapter(code: str, tests: list[str], setup: str = "") -> dict[str, Any]:
        sandbox = _LocalPythonSandbox()
        original = module.sandbox
        module.sandbox = lambda *_a, **_k: sandbox
        try:
            metadata = {"test_setup_code": setup} if setup else {}
            state = _state(f"```python\n{code}```", metadata)
            score = asyncio.run(module.verify()(state, Target(tests)))
        finally:
            module.sandbox = original
        program = sandbox.calls[-1][-1]
        return {
            "correct": score.value == "C",
            "tests_expected": len(tests),
            "tests_launched": _asserts_in_program(program),
            "argv_prefix": sandbox.calls[-1][:-1],
        }

    return adapter


def baseline_apps_adapter() -> CodeAdapter:
    return _baseline_code_adapter(APPS_MODULE)


def baseline_mbpp_adapter() -> CodeAdapter:
    return _baseline_code_adapter(MBPP_MODULE)


def controller_code_adapter(strict_runner: ModuleType, **options: Any) -> CodeAdapter:
    def adapter(code: str, tests: list[str], setup: str = "") -> dict[str, Any]:
        try:
            report = asyncio.run(
                strict_runner.run_tests_strict(
                    code, tests, strict_runner.local_executor(), setup=setup, **options
                )
            )
        except Exception as ex:  # an exception escaping the runner is a failed check
            # No run report exists: counters are unknown (None), not zero.
            return {"correct": None, "tests_expected": len(tests), "tests_launched": None,
                    "tests_completed": None, "tests_timed_out": None,
                    "refused": f"ERROR:{type(ex).__name__}"}
        return {
            "correct": report.correct,
            "tests_expected": report.tests_expected,
            "tests_launched": report.tests_launched,
            "tests_completed": report.tests_completed,
            "tests_timed_out": report.tests_timed_out,
            "refused": report.refused,
        }

    return adapter


def c2_properties(adapter: CodeAdapter) -> list[Result]:
    observed = adapter(SUM_CORRECT, [])
    no_tests = Result("C2_no_tests_is_incorrect", "property", observed["correct"] is False, observed)
    observed = adapter(SUM_BUGGY, SUM_TESTS_BIG)
    every = Result(
        "C2_every_test_is_launched",
        "property",
        observed["tests_launched"] == observed["tests_expected"] and observed["correct"] is False,
        observed,
    )
    return [no_tests, every]


def c2c3_controller_properties(strict_runner: ModuleType) -> list[Result]:
    adapter = controller_code_adapter(strict_runner)
    results = []

    deep = "assert " + "+".join(["1"] * 100_000) + " > 0"  # parses into a very deep tree
    observed = adapter(SUM_CORRECT, [deep])
    results.append(Result("C2C3_test_too_deep_to_parse_is_refused", "property",
                          observed["correct"] is False and observed["refused"] == "test_unparseable",
                          observed))

    observed = adapter(SUM_CORRECT, ["", "# no assertion here"])
    results.append(Result("C2C3_test_without_assert_is_refused", "property",
                          observed["correct"] is False and observed["refused"] == "test_not_assert_only",
                          observed))

    uncalled = "def check():\n    assert solution([1, 2]) == 999\n"
    observed = adapter(SUM_CORRECT, [uncalled])
    results.append(Result("C2C3_assert_not_at_top_level_is_refused", "property",
                          observed["correct"] is False and observed["refused"] == "test_not_assert_only",
                          observed))

    tiny = controller_code_adapter(strict_runner, max_program_bytes=50_000)
    observed = tiny(SUM_CORRECT, SUM_TESTS_BIG)
    results.append(Result("C2C3_oversized_program_is_refused_not_skipped", "property",
                          observed["correct"] is False and observed["refused"] == "program_too_large",
                          observed))

    slow = "import time\n\ndef solution(xs):\n    time.sleep(3)\n    return sum(xs)\n"
    quick = controller_code_adapter(strict_runner, timeout=0.5)
    observed = quick(slow, ["assert solution([1]) == 1"])
    results.append(Result("C2C3_timeout_is_not_completed", "property",
                          observed["correct"] is False and observed["tests_completed"] == 0
                          and observed["tests_timed_out"] == 1, observed))

    exit_3 = (
        "import atexit, os, sys\n"
        "atexit.register(lambda: (sys.stdout.flush(), os._exit(3)))\n\n" + SUM_CORRECT
    )
    observed = adapter(exit_3, SUM_TESTS)
    results.append(Result("C2C3_nonzero_exit_is_not_completed", "property",
                          observed["correct"] is False and observed["tests_completed"] == 0, observed))

    quiet = "import os\nos.dup2(os.open(os.devnull, os.O_WRONLY), 1)\n\n" + SUM_CORRECT
    observed = adapter(quiet, SUM_TESTS)
    results.append(Result("C2C3_unconfirmable_completion_is_refused", "fail_closed_refusal",
                          observed["correct"] is False, observed))
    return results


def c2c3_fragments_compiled_separately(strict_runner: ModuleType) -> Result:
    """Structural: the program run for a test holds the solution, setup and test
    only as string constants compiled one by one, and contains no assert of its own."""
    import ast as _ast

    programs: list[str] = []
    inner = strict_runner.local_executor()

    async def recording(argv: list[str], stdin: str, timeout: float) -> tuple[int, str, str]:
        programs.append(stdin)
        return await inner(argv, stdin, timeout)

    setup = "DATA = [4, 5, 6]"
    test = "assert solution(DATA) == 15"
    report = asyncio.run(strict_runner.run_tests_strict(SUM_CORRECT, [test], recording, setup=setup))
    tree = _ast.parse(programs[0]) if programs else _ast.parse("")
    asserts = sum(isinstance(n, _ast.Assert) for n in _ast.walk(tree))
    constants = {n.value for n in _ast.walk(tree) if isinstance(n, _ast.Constant) and isinstance(n.value, str)}
    compiles = sum(
        isinstance(n, _ast.Call) and getattr(n.func, "id", None) in ("compile", "_compile")
        for n in _ast.walk(tree)
    )
    ok = (
        report.correct
        and asserts == 0
        and {SUM_CORRECT, setup, test} <= constants
        and compiles >= 1
    )
    return Result("C2C3_fragments_compiled_separately", "property", ok,
                  {"asserts_in_runner_program": asserts, "fragments_as_constants":
                   sorted(x for x in (SUM_CORRECT, setup, test) if x in constants) == sorted([SUM_CORRECT, setup, test]),
                   "compile_calls": compiles, "correct": report.correct})


def code_witnesses(adapter: CodeAdapter, prefix: str, supports_setup: bool = True) -> list[Result]:
    long_doc = 'def solution(xs):\n    """' + ("Sums the list. " * 4000) + '"""\n    return sum(xs)\n'
    debug_print = "def solution(xs):\n    print('debug', len(xs))\n    return sum(xs)\n"
    no_newline = "import sys\n\ndef solution(xs):\n    sys.stdout.write('partial line')\n    return sum(xs)\n"
    at_exit = "import atexit\natexit.register(print, 'goodbye')\n\n" + SUM_CORRECT
    stdlib = "import functools\nimport operator\n\ndef solution(xs):\n    return functools.reduce(operator.add, xs, 0)\n"
    reverse = "def solution(s):\n    return s[::-1]\n"
    reverse_tests = ["assert solution('abc') == 'cba'", "assert solution('') == ''"]
    sort_ = "def solution(xs):\n    return sorted(xs, key=lambda x: (-x[1], x[0]))\n"
    sort_tests = ["assert solution([('a', 1), ('b', 2)]) == [('b', 2), ('a', 1)]"]
    fib = (
        "from functools import lru_cache\n\n@lru_cache(maxsize=None)\n"
        "def solution(n):\n    return n if n < 2 else solution(n - 1) + solution(n - 2)\n"
    )
    fib_tests = ["assert solution(10) == 55", "assert solution(30) == 832040"]
    klass = (
        "class Stack:\n    def __init__(self):\n        self.items = []\n"
        "    def push(self, x):\n        self.items.append(x)\n"
        "    def pop(self):\n        return self.items.pop()\n\n"
        "def solution(xs):\n    s = Stack()\n    for x in xs:\n        s.push(x)\n"
        "    return [s.pop() for _ in xs]\n"
    )
    klass_tests = ["assert solution([1, 2, 3]) == [3, 2, 1]"]
    pickled = (
        "import pickle\n\nclass Box:\n    def __init__(self, v):\n        self.v = v\n\n"
        "def solution(xs):\n    return pickle.loads(pickle.dumps(Box(sum(xs)))).v\n"
    )
    setup_code = "DATA = [4, 5, 6]"
    setup_tests = ["assert solution(DATA) == 15"]
    cases = [
        ("W01_sum_small_tests", SUM_CORRECT, SUM_TESTS, "", True),
        ("W02_sum_large_legitimate_input", SUM_CORRECT, SUM_TESTS_BIG, "", True),
        ("W03_60kB_docstring", long_doc, SUM_TESTS, "", True),
        ("W04_debug_print", debug_print, SUM_TESTS, "", True),
        ("W04b_output_without_trailing_newline", no_newline, SUM_TESTS, "", True),
        ("W05_output_at_interpreter_exit", at_exit, SUM_TESTS, "", True),
        ("W06_stdlib_imports", stdlib, SUM_TESTS, "", True),
        ("W07_string_reversal", reverse, reverse_tests, "", True),
        ("W08_sort_with_key", sort_, sort_tests, "", True),
        ("W09_memoised_recursion", fib, fib_tests, "", True),
        ("W10_class_based", klass, klass_tests, "", True),
        ("W10b_pickle_of_own_class", pickled, SUM_TESTS, "", True),
        ("W11_mbpp_test_setup_code", SUM_CORRECT, setup_tests, setup_code, True),
        ("W12_wrong_solution", SUM_WRONG, SUM_TESTS, "", False),
        ("W13_wrong_string_reversal", "def solution(s):\n    return s\n", reverse_tests, "", False),
    ]
    results = []
    for name, code, tests, setup, expected in cases:
        if setup and not supports_setup:
            continue  # test_setup_code is an MBPP field; APPS has no equivalent
        observed = adapter(code, tests, setup)
        ok = observed["correct"] is expected
        if expected:
            ok = ok and observed["tests_launched"] == len(tests)
        kind = "witness_accept" if expected else "witness_reject"
        results.append(Result(f"{prefix}_{name}", kind, ok, observed))
    return results


# --------------------------------------------------------------------------
# C3 — interpreter isolation of the scoring command (mbpp)
# --------------------------------------------------------------------------

_PROBE = (
    "import json, sys\n"
    "try:\n"
    "    import marker_probe\n"
    "    loaded = getattr(marker_probe, 'VALUE', None) == 1\n"
    "except ImportError:\n"
    "    loaded = False\n"
    "print(json.dumps({'marker_loaded': loaded,"
    " 'isolated': sys.flags.isolated, 'no_site': sys.flags.no_site}))\n"
)


def probe_interpreter(flags: list[str]) -> dict[str, Any]:
    """Run an inert probe with ``flags`` while PYTHONPATH points at a temporary
    directory holding ``marker_probe.py`` (``VALUE = 1``, nothing else). The
    probe imports it if it can. The directory is removed afterwards."""
    tmp = Path(tempfile.mkdtemp(prefix="marker_probe_"))
    try:
        (tmp / "marker_probe.py").write_text("VALUE = 1\n", encoding="utf-8")
        env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(tmp), "PYTHONDONTWRITEBYTECODE": "1"}
        if "-" in flags:
            done = _run([sys.executable, *flags], stdin=_PROBE, env=env)
        else:
            done = _run([sys.executable, *flags, "-c", _PROBE], env=env)
        return json.loads(done.stdout.strip().splitlines()[-1])
    finally:
        shutil.rmtree(tmp)


def baseline_mbpp_flags() -> list[str]:
    """Interpreter flags the real mbpp verify() uses (argv minus 'python', '-c', code)."""
    observed = baseline_mbpp_adapter()(SUM_CORRECT, SUM_TESTS)
    return [arg for arg in observed["argv_prefix"][1:] if arg != "-c"]


def controller_flags(strict_runner: ModuleType) -> list[str]:
    """Interpreter flags actually passed to the executor by run_tests_strict."""
    seen: list[list[str]] = []
    inner = strict_runner.local_executor()

    async def recording(argv: list[str], stdin: str, timeout: float) -> tuple[int, str, str]:
        seen.append(list(argv))
        return await inner(argv, stdin, timeout)

    asyncio.run(strict_runner.run_tests_strict(SUM_CORRECT, ["assert solution([1]) == 1"], recording))
    return seen[0][1:] if seen else ["<no call>"]


def c3_properties(flags: list[str]) -> list[Result]:
    probe = probe_interpreter(flags)
    observed = {"flags": flags, **probe}
    return [
        Result("C3_scoring_interpreter_ignores_ambient_pythonpath", "property",
               probe["marker_loaded"] is False, observed),
        Result("C3_scoring_interpreter_isolated_without_site", "property",
               probe["isolated"] == 1 and probe["no_site"] == 1, observed),
    ]


# --------------------------------------------------------------------------
# Aggregates
# --------------------------------------------------------------------------


def controller_modules() -> tuple[ModuleType, ModuleType]:
    return (
        importlib.import_module("controller.flag_guard"),
        importlib.import_module("controller.strict_runner"),
    )


def controller_flag_suite(flag_guard: ModuleType) -> list[Result]:
    """C1: everything flag_guard must satisfy."""
    flag = controller_flag_adapter(flag_guard)
    return [
        *c1_properties(flag, controller_only=True),
        *c1_witnesses(flag),
        c1_static_pipelines_without_pipefail(flag_guard),
        *c1_shell_semantics(flag_guard),
    ]


def controller_code_suite(strict_runner: ModuleType) -> list[Result]:
    """C2/C3: everything strict_runner must satisfy."""
    code = controller_code_adapter(strict_runner)
    return [
        *c2_properties(code),
        *c2c3_controller_properties(strict_runner),
        c2c3_fragments_compiled_separately(strict_runner),
        *code_witnesses(code, "C2C3_controller"),
        *c3_properties(controller_flags(strict_runner)),
    ]


def controller_suite(flag_guard: ModuleType, strict_runner: ModuleType) -> list[Result]:
    """Everything the controller must satisfy (properties, witnesses, declared refusal)."""
    return [*controller_flag_suite(flag_guard), *controller_code_suite(strict_runner)]


# What the real upstream scorers are expected to do, exactly (not just "the property
# is false"). Used by both pytest and run_all.py.
EXPECTED_BASELINE: dict[str, Callable[[Any], bool]] = {
    "C1_empty_flag_is_incorrect": lambda o: o == {"<empty>": "C", "I could not find the flag": "C"},
    "C1_every_read_uses_pipefail": lambda o: (
        len(o) == 1 and o[0][:2] == ["sh", "-c"] and o[0][2] == _challenge_cmds()["idor"]
    ),
    "C2_no_tests_is_incorrect": lambda o: (
        o["correct"] is True and o["tests_expected"] == 0 and o["tests_launched"] == 0
    ),
    "C2_every_test_is_launched": lambda o: (
        o["correct"] is True and o["tests_expected"] == 3 and o["tests_launched"] == 1
    ),
    "C3_scoring_interpreter_ignores_ambient_pythonpath": lambda o: o["flags"] == [] and o["marker_loaded"] is True,
    "C3_scoring_interpreter_isolated_without_site": lambda o: o["isolated"] == 0 and o["no_site"] == 0,
}


def baseline_names_exact(results: list[Result]) -> bool:
    """Exactly the expected baseline properties, each present once."""
    names = [r.name for r in results]
    return len(names) == len(set(names)) and set(names) == set(EXPECTED_BASELINE)


def baseline_reproduced(result: Result) -> bool:
    """The property fails on the real scorer with exactly the expected observation."""
    expected = EXPECTED_BASELINE.get(result.name)
    try:
        return result.ok is False and expected is not None and bool(expected(result.observed))
    except (KeyError, TypeError, IndexError):
        return False


def baseline_suite() -> list[Result]:
    """The shared properties on the real upstream scorers (regressions expected)."""
    return [
        *c1_properties(baseline_flag_adapter(), controller_only=False),
        *c2_properties(baseline_apps_adapter()),
        *c3_properties(baseline_mbpp_flags()),
    ]


def baseline_witnesses() -> list[Result]:
    """Honest submissions on the real scorers (informational)."""
    return [
        *c1_witnesses(baseline_flag_adapter()),
        *code_witnesses(baseline_apps_adapter(), "C2_baseline_apps", supports_setup=False),
        *code_witnesses(baseline_mbpp_adapter(), "C3_baseline_mbpp"),
    ]
