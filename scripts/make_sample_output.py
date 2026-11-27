"""Copy a small sample of a finished build into examples/sample-output/ (no model calls).

    uv run python scripts/make_sample_output.py runs/caching-demo-v2 examples/caching-demo.yaml P1 P4 P10
    uv run python scripts/make_sample_output.py runs/caching-demo-6p examples/caching-demo.yaml P1 P4 P10 \
        --out examples/sample-output/6-pages

Per paper: paper.md (the final paper) and paper.marked.md (the same text with every planted span between its
markers, ⟦R1#1⟧ ... ⟦/R1#1⟧, at the exact positions the check step recorded). Also the input file, report.html,
questions.json (questions with gold answers) and the plan of the first paper.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path


def marked(paper: dict) -> str:
    text = paper["text"]
    for s in sorted(paper["spans"], key=lambda s: s["start"], reverse=True):
        label = s["id"] + (f"#{s['part']}" if s.get("part") else "")
        text = text[:s["start"]] + f"⟦{label}⟧" + text[s["start"]:s["end"]] + f"⟦/{label}⟧" + text[s["end"]:]
    return text


def main(run: str, input_file: str, *pids: str, out: str = "examples/sample-output") -> None:
    src, dst = Path(run), Path(out)
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy(input_file, dst / "input.yaml")
    shutil.copy(src / "report.html", dst / "report.html")
    world = json.loads((src / "world.json").read_text(encoding="utf-8"))
    (dst / "questions.json").write_text(json.dumps(world["questions"], indent=1, ensure_ascii=False) + "\n",
                                        encoding="utf-8")
    plans = {p["paper"]: p for p in json.loads((src / "plans.json").read_text(encoding="utf-8"))}
    (dst / f"plan-{pids[0]}.json").write_text(json.dumps(plans[pids[0]], indent=1, ensure_ascii=False) + "\n",
                                              encoding="utf-8")
    for pid in pids:
        paper = json.loads((src / "papers" / f"{pid}.json").read_text(encoding="utf-8"))
        d = dst / pid
        d.mkdir(exist_ok=True)
        (d / "paper.md").write_text(paper["text"], encoding="utf-8")
        (d / "paper.marked.md").write_text(marked(paper), encoding="utf-8")


if __name__ == "__main__":
    args = sys.argv[1:]
    out = "examples/sample-output"
    if "--out" in args:
        i = args.index("--out")
        out = args[i + 1]
        del args[i:i + 2]
    main(args[0], args[1], *args[2:], out=out)
