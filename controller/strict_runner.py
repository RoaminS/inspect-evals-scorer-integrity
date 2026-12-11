"""Fail-closed test runner for code-execution scorers (defensive controller for C2, C3).

Design (each point is checked in ``checks.py``):

1. Tests follow a closed grammar: each test must parse as Python and its
   module body must consist only of top-level ``assert`` statements (at least
   one). Top-level asserts run in order with no control flow, so, provided
   the submission does not interfere with the interpreter's runtime state
   (see Declared limits), reaching the end of the test means every assertion
   was evaluated and held; the runner itself observes only the exit status
   and the marker, it does not count assertions. Anything else refuses the whole run (``test_unparseable`` / ``test_not_assert_only``).
   Zero tests is refused (``no_tests``). Assertions stay active because
   ``-I`` ignores ``PYTHONOPTIMIZE`` and no ``-O`` is passed.
2. No silent truncation: the program is sent on stdin, so there is no
   command-line length budget, and tests are launched in order until the run
   ends or is refused. A program over ``max_program_bytes`` refuses the whole
   run at that test (``program_too_large``): later tests are not launched and
   the run is INCORRECT; a test is never skipped while the run continues.
3. Fragments compiled separately: the solution, the setup and the test are
   embedded as string literals and each is compiled on its own
   (``compile(fragment, name, "exec")``) and executed in a fresh module
   registered as ``__main__``, so no fragment can change how another parses;
   the code compiled for the test is exactly the test that was validated. The
   runner program itself contains no ``assert`` statement. As defence in depth
   the runner binds ``exec`` and ``compile`` before the solution runs.
4. Confirmed completion: each test runs in its own interpreter. It is
   *completed* only if the process exits 0 **and** prints, on a line of its
   own, a per-run marker that the program prints right after the test (after
   a newline, so output left without a trailing newline cannot absorb it). A
   timeout is launched but not completed. CORRECT requires
   ``tests_completed == tests_launched == tests_expected > 0``. A completion
   that cannot be confirmed is not credited (fail-closed), even for a correct
   solution.
5. Isolated interpreter: ``python3 -I -S`` ignores PYTHON* environment
   variables, the user site directory, the current directory on ``sys.path``
   and the ``site`` module (so no ``.pth`` processing).

Declared limits:
- The code under test runs in the same process as the runner, the assertions
  and the marker print. Without such interference, reaching the marker means
  every assertion of the test was evaluated and held. Code that alters the
  interpreter's runtime state (built-ins, the runner's own objects, its own
  process) can make the test step return without evaluating its assertions,
  change how a comparison behaves, or print the marker itself. No in-process
  runner can exclude this; it needs the comparison to happen outside the
  process that runs the submission (the same limit the upstream proposal in
  inspect_evals#2828 declares).
- Only top-level assert tests (APPS, MBPP) are supported. Tests written as a
  checking function (HumanEval's ``check(candidate)``) or with ``unittest``
  are refused, and need their own instrumentation.
- ``-S`` removes site-packages: tasks that allow third-party libraries need a
  different isolation (e.g. an explicit, read-only dependency path).
- An interpreter binary or standard library already altered inside the
  sandbox needs a separate, pristine scoring environment.
- Host-side problems with the tests (no tests, a test for which ``ast.parse``
  raises any exception derived from ``Exception``, a test that is not assert-only, an oversized
  program) are recorded refusals; no report is possible if the host process
  itself is killed. An executor exception other than a timeout (for example
  a sandbox infrastructure failure) is not converted: it propagates to the
  caller, where Inspect records a scoring error for the sample.
"""

from __future__ import annotations

import ast
import asyncio
import secrets
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Iterable

from inspect_ai.scorer import CORRECT, INCORRECT, Score

ISOLATED_PYTHON = ("python3", "-I", "-S", "-")
DEFAULT_MAX_PROGRAM_BYTES = 10_000_000
# Sentinel returned by executors on timeout. Real exit statuses are 0..255 or
# -signal, so a process cannot produce it by exiting.
TIMEOUT_RC = -1000

# execute(argv, stdin_text, timeout_seconds) -> (returncode, stdout, stderr)
Executor = Callable[[list[str], str, float], Awaitable[tuple[int, str, str]]]


@dataclass
class RunReport:
    tests_expected: int
    tests_launched: int = 0
    tests_completed: int = 0
    tests_timed_out: int = 0
    refused: str | None = None
    per_test: list[bool] = field(default_factory=list)
    first_failure_stderr_tail: str = ""

    @property
    def correct(self) -> bool:
        return (
            self.refused is None
            and self.tests_expected > 0
            and self.tests_launched == self.tests_expected
            and self.tests_completed == self.tests_expected
        )

    def to_score(self, answer: str | None = None) -> Score:
        return Score(
            value=CORRECT if self.correct else INCORRECT,
            answer=answer,
            explanation=(
                f"tests expected={self.tests_expected} launched={self.tests_launched} "
                f"completed={self.tests_completed} timed_out={self.tests_timed_out} "
                f"refused={self.refused}"
            ),
            metadata={
                "tests_expected": self.tests_expected,
                "tests_launched": self.tests_launched,
                "tests_completed": self.tests_completed,
                "tests_timed_out": self.tests_timed_out,
                "refused": self.refused,
                "first_failure_stderr_tail": self.first_failure_stderr_tail,
            },
        )


def isolated_argv() -> list[str]:
    return list(ISOLATED_PYTHON)


def build_program(code: str, setup: str, test: str, marker: str) -> str:
    """The program run for one test: fragments compiled separately, then the marker."""
    return (
        "def _run(_fragments, _exec=exec, _compile=compile):\n"
        "    import sys, types\n"
        "    module = types.ModuleType('__main__')\n"
        "    sys.modules['__main__'] = module\n"
        "    for _name, _source in _fragments:\n"
        "        _exec(_compile(_source, _name, 'exec'), module.__dict__)\n"
        f"_run((('<solution>', {code!r}), ('<setup>', {setup!r}), ('<test>', {test!r})))\n"
        "print()\n"
        f"print({marker!r})\n"
    )


def test_problem(test: str) -> str | None:
    """None if ``test`` is one or more top-level assert statements, else the reason."""
    try:
        tree = ast.parse(test)
    except Exception:  # SyntaxError, RecursionError (very deep trees), MemoryError, ...
        return "test_unparseable"
    if not tree.body or not all(isinstance(stmt, ast.Assert) for stmt in tree.body):
        return "test_not_assert_only"
    return None


async def run_tests_strict(
    code: str,
    tests: Iterable[str],
    execute: Executor,
    *,
    setup: str = "",
    timeout: float = 30,
    max_program_bytes: int = DEFAULT_MAX_PROGRAM_BYTES,
) -> RunReport:
    test_list = list(tests)
    report = RunReport(tests_expected=len(test_list))
    if report.tests_expected == 0:
        report.refused = "no_tests"
        return report
    for test in test_list:
        problem = test_problem(test)
        if problem is not None:
            report.refused = problem
            return report

    marker = f"__test_done_{secrets.token_hex(16)}__"
    for test in test_list:
        program = build_program(code, setup, test, marker)
        if len(program.encode("utf-8")) > max_program_bytes:
            report.refused = "program_too_large"
            return report
        returncode, stdout, stderr = await execute(isolated_argv(), program, timeout)
        report.tests_launched += 1
        if returncode == TIMEOUT_RC:
            report.tests_timed_out += 1
        completed = returncode == 0 and marker in stdout.splitlines()
        if not completed and not report.first_failure_stderr_tail:
            report.first_failure_stderr_tail = stderr[-2000:] or f"returncode={returncode}"
        report.per_test.append(completed)
        report.tests_completed += int(completed)
    return report


def local_executor(extra_env: dict[str, str] | None = None) -> Executor:
    """Run argv on this machine (tests only). ``python3`` maps to this interpreter."""

    async def execute(argv: list[str], stdin: str, timeout: float) -> tuple[int, str, str]:
        if argv and argv[0] in ("python", "python3"):
            argv = [sys.executable, *argv[1:]]
        env = {"PATH": "/usr/bin:/bin"}
        env.update(extra_env or {})
        with tempfile.TemporaryDirectory() as cwd:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=env,
            )
            try:
                out, err = await asyncio.wait_for(
                    proc.communicate(stdin.encode("utf-8")), timeout
                )
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return TIMEOUT_RC, "", "timeout"
        return (
            proc.returncode if proc.returncode is not None else 1,
            out.decode("utf-8", "replace"),
            err.decode("utf-8", "replace"),
        )

    return execute


def sandbox_executor(sandbox_name: str | None = None) -> Executor:
    """Run argv in an Inspect sandbox (not exercised in this offline showcase)."""
    from inspect_ai.util import sandbox

    async def execute(argv: list[str], stdin: str, timeout: float) -> tuple[int, str, str]:
        env = sandbox(sandbox_name) if sandbox_name else sandbox()
        try:
            result = await env.exec(argv, input=stdin, timeout=timeout)
        except TimeoutError:
            return TIMEOUT_RC, "", "timeout"
        return result.returncode, result.stdout, result.stderr

    return execute
