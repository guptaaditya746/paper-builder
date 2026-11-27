"""The whole build with fake models: every output written, report.html with the main numbers and the notes."""
from __future__ import annotations

from pathlib import Path

from paperbuilder import build, config, formats
from paperbuilder.schema import read_yaml

ROOT = Path(__file__).resolve().parents[3]


def fake(role, system, user):
    return '{"claims": []}' if role == "reader" else '{"subject":"yes","measure":"yes","value":"yes","evidence":null}'


def test_fake_build_writes_everything_and_the_report(tmp_path):
    data = read_yaml((ROOT / "examples" / "caching-demo.yaml").read_text(encoding="utf-8"))
    s = config.settings({"cache_dir": str(tmp_path / "cache"), "roles": {
        "writer": {"provider": "fake"}, "verifier": {"provider": "fake", "model": "v"},
        "reader": {"provider": "fake", "model": "r"}}}, tmp_path)
    s.notes.append(config.SAME_MODEL_NOTE)          # as allow_same_model would add it
    r = build.build(data, s, tmp_path / "out", fake=fake)
    out = tmp_path / "out"
    assert r["papers"]["ok"] == r["papers"]["planned"] == 10
    for name in ("solution.json", "world.json", "plans.json", "report.json", "report.html", "calls.jsonl"):
        assert (out / name).is_file(), name
    assert len(list((out / "papers").glob("*.md"))) == 10
    assert formats.validate(read_yaml((out / "world.json").read_text()), "world") == []
    page = (out / "report.html").read_text()
    for words in ("Fact recall", "Writer precision", "Papers with a contradiction", "verifier is the same model as writer",
                  "Most common reasons spans failed"):
        assert words in page, words
    e = build.estimate(data, s)
    assert e["paragraphs"] > 0 and e["total"]["calls"] >= e["paragraphs"] and e["notes"] == s.notes


def test_build_only_some_papers_keeps_the_others(tmp_path):
    data = read_yaml((ROOT / "examples" / "caching-demo.yaml").read_text(encoding="utf-8"))
    data["defaults"].pop("pages", None)
    s = config.settings({"cache_dir": str(tmp_path / "cache"), "roles": {
        "writer": {"provider": "fake"}, "verifier": {"provider": "fake", "model": "v"},
        "reader": {"provider": "fake", "model": "r"}}}, tmp_path)
    out = tmp_path / "out"
    build.build(data, s, out, fake=fake)
    keep = (out / "papers" / "P2.json").read_text()
    (out / "papers" / "P2.json").write_text(keep.replace("\"text\": \"", "\"text\": \"KEPT "), encoding="utf-8")
    r = build.build(data, s, out, fake=fake, only={"P3"})
    assert r["papers"]["ok"] == 10
    assert "KEPT " in (out / "papers" / "P2.json").read_text()      # not written again
