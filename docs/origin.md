# Origin of copied code

paper-builder does not import paper-factory or thesis-scorer. Some of their code was copied in on 27 Nov 2026. This file records where that code came from, so differences can be traced.

## Sources

| Source repo | Commit | Copied |
|---|---|---|
| paper-factory (`thesis-research-agent/services/paper-factory`, github.com/guptaaditya746/Paper-factory) | `3242e47f8119420fc239630025b2a0abb0996461` | `src/paperfactory/`: quant, plan, levels, names, text, world, packs, topics, cost, realism (+ tests), `packs/` folder, `worlds/law-pilot.json` (as test data) |
| thesis-scorer (`thesis-research-agent/services/thesis-scorer`) | `79be20a4b8814cf98cbbeef021a7f71788e33551` | `src/thesis_scorer/stats.py`, `tests/test_stats.py` |

## Changes made while copying

- Imports renamed: `paperfactory` → `paperbuilder`, `thesis_scorer.stats` → `paperbuilder.stats`.
- `text.py`: `NUM`, `SIGN_BEFORE`, `canon` and `numbers_in` added, copied from paper-factory `numspans.py`. `realism.py` imports `numbers_in` from `text.py`.
- `topics.py`: the OpenAlex key file comes from `config.yaml` (`env_file`) through the new `config.py`, not from the thesis repo root.
- Tests: `law-pilot.json` moved to `tests/data/`; `test_world.py` and `test_names.py` pass a small `SimpleNamespace(papers=3, seed=1, clusters=0)` instead of paper-factory's `config.Settings`.
- `test_realism.py`: 3 tests skipped ("needs blind reader, phase 5"); they need `readback.py` and `numspans.py`.

## Known difference from the commit

The `packs/` folder was copied from paper-factory's working folder before commit `3242e47`. At that time `packs/genres/argument/genre.json` and `packs/genres/synthesis/genre.json` had unsaved edits, and `genre_v2.json` / `genre_v1.json` were not yet tracked. The copied genre files may therefore differ from that commit. The genre packs are thesis-specific and will be replaced by the CS packs.
