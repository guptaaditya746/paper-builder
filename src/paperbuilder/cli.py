"""Command line: paperbuilder lint | estimate | build | report | realism."""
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


def _load(path: str, cfg: str):
    from pathlib import Path

    from paperbuilder import config
    from paperbuilder.schema import read_yaml
    return read_yaml(Path(path).read_text(encoding="utf-8")), config.read(cfg)


def cmd_estimate(path: str, cfg: str = "config.yaml", out: str | None = None) -> int:
    from paperbuilder import build
    if cmd_lint(path):
        return 1
    data, s = _load(path, cfg)
    e = build.estimate(data, s)
    print(f"\n{e['papers']} papers, {e['paragraphs']} paragraphs, {e['spans']} spans to verify")
    for role, r in e["roles"].items():
        cost = "unknown (no price)" if r["cost_usd"] is None else f"${r['cost_usd']:.4f}"
        print(f"  {role:9} {r['model']:20} {r['calls']:5} calls  {r['tokens_in']:>9,} in  {r['tokens_out']:>7,} out"
              f"  {cost:>10}  ~{r['minutes']} min")
    t = e["total"]
    cost = "unknown" if t["cost_usd"] is None else f"${t['cost_usd']:.4f}"
    print(f"  {'total':9} {'':20} {t['calls']:5} calls  {t['tokens_in']:>9,} in  {t['tokens_out']:>7,} out"
          f"  {cost:>10}  ~{t['minutes']:.0f} min if roles run one after another")
    for a in e["assumptions"]:
        print(f"  assumes: {a}")
    for n in e["notes"]:
        print(f"  NOTE: {n}")
    return 0


def cmd_build(path: str, cfg: str = "config.yaml", out: str | None = None) -> int:
    from pathlib import Path

    from paperbuilder import build
    if cmd_lint(path):
        return 1
    data, s = _load(path, cfg)
    dest = Path(out or Path("runs") / str(data["dataset"]))
    r = build.build(data, s, dest)
    print(f"\n{r['papers']['ok']} of {r['papers']['planned']} papers ok -> {dest / 'report.html'}")
    return 0 if r["papers"]["ok"] == r["papers"]["planned"] else 1


def cmd_reverify(path: str, cfg: str = "config.yaml", out: str | None = None) -> int:
    from pathlib import Path

    from paperbuilder import build
    data, s = _load(path, cfg)
    dest = Path(out or Path("runs") / str(data["dataset"]))
    build.reverify(data, s, dest)
    print(f"verified again (no new writing) -> {dest / 'report.html'}; the old report is report.before.json")
    return 0


def cmd_realism(sample: str, papers: str, out: str | None = None) -> int:
    from pathlib import Path

    from paperbuilder import realsample
    j, m = realsample.run_compare(Path(sample), Path(papers), Path(out) if out else None)
    print(m.read_text(encoding="utf-8"))
    print(f"-> {m} and {j}")
    return 0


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
    "estimate": ("estimate model calls, tokens and cost of a build", cmd_estimate),
    "build": ("build the papers and the report", cmd_build),
    "reverify": ("verify a finished build again, without writing anything new", cmd_reverify),
    "report": ("write report.html for a finished build", later("report", 6)),
    "realism": ("compare a build's papers with real CS papers per subfield (text statistics)", cmd_realism),
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="paperbuilder",
                                 description="Build synthetic computer-science papers from questions and answers.")
    sub = ap.add_subparsers(dest="command", required=True)
    for name, (help_, _) in COMMANDS.items():
        sp = sub.add_parser(name, help=help_)
        if name == "realism":
            sp.add_argument("--sample", required=True, help="real-paper manifest, e.g. data/realism/manifest-cs.json")
            sp.add_argument("--papers", required=True, help="a build's papers folder (*.md), e.g. runs/<build>/papers")
            sp.add_argument("--out", default=None, help="output folder (default <papers>/../realism)")
            continue
        sp.add_argument("input", help="the input file, e.g. examples/caching-demo.yaml")
        if name in ("estimate", "build", "reverify"):
            sp.add_argument("--config", default="config.yaml", help="model roles (see config.example.yaml)")
            sp.add_argument("--out", default=None, help="output folder (default runs/<dataset>)")
    a = ap.parse_args(argv)
    if a.command == "realism":
        return cmd_realism(a.sample, a.papers, a.out)
    if a.command in ("estimate", "build", "reverify"):
        return COMMANDS[a.command][1](a.input, a.config, a.out)
    return COMMANDS[a.command][1](a.input)


if __name__ == "__main__":
    sys.exit(main())
