"""Command line: paperbuilder lint | estimate | build | reverify | variant | report | export | realism."""
from __future__ import annotations

import argparse
import json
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


def cmd_build(path: str, cfg: str = "config.yaml", out: str | None = None, papers: str | None = None) -> int:
    from pathlib import Path

    from paperbuilder import build
    if cmd_lint(path):
        return 1
    data, s = _load(path, cfg)
    dest = Path(out or Path("runs") / str(data["dataset"]))
    only = {p.strip() for p in papers.split(",") if p.strip()} if papers else None
    r = build.build(data, s, dest, only=only)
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


def cmd_variant(path: str, cfg: str, base: str | None, out: str | None, change: str) -> int:
    from pathlib import Path

    from paperbuilder import variants
    if cmd_lint(path):
        return 1
    data, s = _load(path, cfg)
    src = Path(base or Path("runs") / str(data["dataset"]))
    try:
        fid = variants.parse_change(change)[0]
        dest = Path(out or Path("runs") / f"{data['dataset']}-variant-{fid}")
        v = variants.variant(data, s, src, dest, change)
    except variants.Refused as e:
        print(f"Refused: {e}")
        return 1
    for q in v["questions"]:
        if q["changed"]:
            print(f"{q['question']} ({q['op']}): {variants._short(q['before'])} -> {variants._short(q['after'])}")
    if not any(q["changed"] for q in v["questions"]):
        print("no answer changes")
    print(f"{len(v['paragraphs']['rewritten'])} paragraph(s) written again, {len(v['paragraphs']['refilled'])} "
          f"refilled; papers checked again: {', '.join(v['papers']['affected']) or 'none'}")
    print(f"new value verified: {'yes' if v['verification']['verified'] else 'NO'} -> {dest / 'variant.json'}")
    return 0 if v["verification"]["verified"] else 1


def cmd_export(run_dir: str, to: str, out: str, domain: str | None = None) -> int:
    from paperbuilder import exporters
    known = exporters.registry()
    if to not in known:
        print(f"unknown export format {to!r}; known: {', '.join(sorted(known)) or 'none (is the package installed?)'}")
        return 2
    try:
        got = known[to].export(run_dir, out, domain=domain)
    except ValueError as e:
        print(f"refused: {e}")
        return 1
    print(json.dumps(got, indent=1, ensure_ascii=False))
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
    "variant": ("change one result of a finished build; rewrite and check only what it touches", cmd_variant),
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
        if name in ("estimate", "build", "reverify", "variant"):
            sp.add_argument("--config", default="config.yaml", help="model roles (see config.example.yaml)")
            sp.add_argument("--out", default=None, help="output folder (default runs/<dataset>"
                            + ("-variant-<fact>)" if name == "variant" else ")"))
        if name == "build":
            sp.add_argument("--papers", default=None, help="write only these papers again, e.g. P3,P5 (the others "
                                                           "are kept from the earlier build in --out)")
        if name == "variant":
            sp.add_argument("--change", required=True, help="<fact-id>=<new value>, e.g. R1=53.0 (a result fact)")
            sp.add_argument("--base", default=None, help="the base build's folder (default runs/<dataset>)")
    ex = sub.add_parser("export", help="write a finished build in another format (plugins: paperbuilder.exporters)")
    ex.add_argument("run_dir", help="the build's run folder, e.g. runs/caching-demo")
    ex.add_argument("--to", default="thesis-seed", help="export format (default thesis-seed)")
    ex.add_argument("--out", required=True, help="output folder (thesis-seed: a data folder; writes seed/ and dataset/)")
    ex.add_argument("--domain", default=None, help="thesis-seed: domain name (default pb_<dataset>)")
    a = ap.parse_args(argv)
    if a.command == "variant":
        return cmd_variant(a.input, a.config, a.base, a.out, a.change)
    if a.command == "export":
        return cmd_export(a.run_dir, a.to, a.out, a.domain)
    if a.command == "realism":
        return cmd_realism(a.sample, a.papers, a.out)
    if a.command == "build":
        return cmd_build(a.input, a.config, a.out, a.papers)
    if a.command in ("estimate", "build", "reverify"):
        return COMMANDS[a.command][1](a.input, a.config, a.out)
    return COMMANDS[a.command][1](a.input)


if __name__ == "__main__":
    sys.exit(main())
