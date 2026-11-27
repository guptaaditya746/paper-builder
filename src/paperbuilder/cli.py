"""Command line: paperbuilder lint | estimate | build | report."""
from __future__ import annotations

import argparse
import sys

from paperbuilder import lint as lint_


def cmd_lint(path: str) -> int:
    problems = lint_.lint_file(path)
    errors = [p for p in problems if p.level == "error"]
    warnings = [p for p in problems if p.level == "warning"]
    for p in problems:
        print(p)
    if errors:
        print(f"\n{len(errors)} error(s), {len(warnings)} warning(s). Fix the errors, then lint again.")
        return 1
    print(f"OK: {path} passes lint" + (f" ({len(warnings)} warning(s))" if warnings else "") + ".")
    return 0


def cmd_solve(path: str) -> int:
    from pathlib import Path

    from paperbuilder import solve
    from paperbuilder.schema import read_yaml
    if cmd_lint(path):
        return 1
    data = read_yaml(Path(path).read_text(encoding="utf-8"))
    sol, outcomes = solve.solve(data)
    for o in outcomes:
        print(f"{'ok  ' if o.ok else 'FAIL'} {o.question} ({o.op}): {o.message}")
    dest = solve.write(sol, outcomes, Path("runs") / str(data["dataset"]))
    print(f"\n{len(sol.studies)} studies, {len(sol.results)} results -> {dest}")
    return 0 if all(o.ok for o in outcomes) else 1


def later(name: str, phase: int):
    def run(path: str) -> int:
        code = cmd_lint(path)
        if code == 0:
            print(f"'{name}' is not built yet (phase {phase}).")
        return code or 2
    return run


COMMANDS = {
    "lint": ("check an input file and explain each problem", cmd_lint),
    "solve": ("find facts that make every answer true, and check them", cmd_solve),
    "estimate": ("estimate model calls, tokens and cost of a build", later("estimate", 4)),
    "build": ("build the papers and the report", later("build", 4)),
    "report": ("write report.html for a finished build", later("report", 6)),
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="paperbuilder",
                                 description="Build synthetic computer-science papers from questions and answers.")
    sub = ap.add_subparsers(dest="command", required=True)
    for name, (help_, _) in COMMANDS.items():
        sub.add_parser(name, help=help_).add_argument("input", help="the input file, e.g. examples/caching-demo.yaml")
    a = ap.parse_args(argv)
    return COMMANDS[a.command][1](a.input)


if __name__ == "__main__":
    sys.exit(main())
