# The blind reader: additions and writer precision (verify step 7b)

`src/paperbuilder/reader.py` reads each checked paper (docs/paper.md) one paragraph at a time and writes one reader-claims file per paper (docs/readclaims.md). From these files it counts writer precision: how much of what a paper says about the world was planted by the plan.

## What the reader sees

The reader model (role `reader` in config.yaml) gets one call per paragraph. The prompt is `src/paperbuilder/prompts/read_paragraph_v1.md`, filled by `render(paragraph_text, section)`. It holds:

- the section name;
- the paragraph text, as printed in the paper.

It gets no facts, no plan, no question, no span markers and no other paragraph. It answers with `$defs/reader_answer` of `readclaims.schema.json`: every claim about named things, each with a verbatim `quote`.

**Tables are not read.** Code makes every table from the plan (docs/draft.md), so the writer cannot add anything there. Table-row spans (form `table`) are left out of precision and coverage.

## What code adds to each claim

1. **Place.** The quote is searched verbatim (exact characters, first occurrence) inside its own paragraph of the paper text. Found: `start` and `end` are its offsets in the paper text. Not found: both are null, and the claim is not used: no entities, no spans, never an addition. Precision counts these as `unplaced_quotes`.
2. **Entities.** Every world entity's `name` and `aliases`, matched in the quote whole-word and case-insensitive, longest name first ("LRU-K" before "LRU"). A name must not touch a letter, digit or `_`, nor be followed by `-` or `.` and a digit. A name shared by two entities gives both ids. Ids are sorted.
3. **Spans.** The planted prose spans (facts and author claims) the quote overlaps by at least one character. A part of a distributed fact is written `R4#2`.
4. **Addition.** True when the quote names a world entity and is not wholly inside planted spans. "Wholly inside" means every letter and digit of the quote lies inside some planted span; spaces and punctuation do not count, so a closing full stop just after a span does not make an addition. A quote that only partly overlaps a span is an addition: its other words say something the plan did not plant.
5. **Id.** `<paper>-<paragraph>-c<n>`, with n counting the reader's claims of that paragraph in its order, placed or not.

A paragraph whose reader answer is rejected (after the caller's two retries) gets no claims and a notes line `unread paragraph: <id> (the reader's answer was rejected)`. A paper with status `failed` is not read; its notes say so.

**Notes.** The settings notes (e.g. "verifier is the same model as writer") are copied first into every file's `notes`. `read(paper, world, caller, notes)` takes them as given, or from `caller.s.notes` when `notes` is None.

## Precision and coverage

`precision(readclaims_files, papers)` takes readclaims files and their checked papers (dicts or paths; matched by paper id) and returns:

- **planted**: the planted prose spans of the papers. Fact spans and author-claim spans both count: the plan put both there, and an author claim is a statement about world entities like any fact. Each span counts once: each part of a distributed fact, and each paragraph's copy of a claim. `planted_by_kind` splits them into facts and claims.
- **additions**: the addition claims, where claims with the same quote position count once.
- **writer precision** = planted / (planted + additions).
- **reader coverage** = planted spans overlapped by at least one placed reader claim / planted spans. A reader that sees little finds few additions and makes precision look good; low coverage shows this. Report the two rates together.

Each rate has `k`, `n`, `rate` and `ci95_exact`: the exact (Clopper-Pearson) 95% interval of `stats.clopper_pearson`. The result also lists:

- `additions_list`, with each addition's quote, entities and spans;
- `uncovered`, the planted spans no claim touched;
- `unplaced`, the quotes not found verbatim;
- `unread_paragraphs`;
- the settings `notes`;
- `by_paper`, with the same rates for each paper.

## Files and calls

- `read_files(paper_paths, world_path, caller, out_dir, notes=None)` writes `out_dir/readclaims-<paper>.json` for each checked paper and checks each file against the schema. The CLI wiring comes later.
- Every reader call goes through `llm.Caller`, so it is cached by input hash and logged in `calls.jsonl`. The paragraphs of a paper are read `max_parallel` at a time.
- `Reader` reads whole Markdown sections for realism's fact-kind count (`realism.run_kinds`). It reads each prose paragraph of the section with the same prompt, and counts the placed claims by `kind`.

## Known limits

- Linking words before a claim ("However, ...") are outside the span. If the reader puts them in the quote, the claim becomes an addition. The prompt asks the reader to leave them out. A hand check on real reader output should measure how often this still happens.
- The reader decides what counts as a claim. Two claims on the same words count once, but two claims on overlapping words count twice.
