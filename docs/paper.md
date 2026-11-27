# Checked papers: the check step's output

The check step (`src/paperbuilder/checkstep.py`, all code) reads one draft (docs/draft.md) with its plan and the world. It does four things:

- checks every marker against the plan and the world;
- fills in the numbers, citations and table references;
- strips the markers;
- records where every fact and claim ends up, by exact character position.

Its output is one checked paper per draft. The schema is `src/paperbuilder/formats/paper.schema.json`.

## The three functions

- `problems(draft, plan, world)` returns a list of problems, in the same style as lint: `level`, `where`, `message`, `fix`. Each problem also has:
  - `paragraph`: the paragraph a repair call can fix. It is `None` when the writer cannot fix the problem: the schema, the plan hash, the paragraph order, the number entries and the tables. Code makes all of these.
  - `check`: a short rule name, such as `missing-span` or `typed-number`.
- `fill(draft, plan, world)` returns the checked paper. It raises `ValueError` if the draft has errors.
- `run(draft, plan, world, repair)` works in four steps:
  1. It runs `problems`.
  2. If every error can be fixed by the writer, each failed paragraph gets one repair call. That paragraph's `attempt` becomes 2.
  3. It checks the draft again.
  4. It returns the filled paper, or a paper with `status: failed` that lists the problems left.

  A paragraph that is already at attempt 2 gets no second repair call. If any error cannot be fixed by the writer, no repair call is made, because the paper fails anyway.

### The repair callable

`repair(paragraph_text: str, problems: list[Problem]) -> str` takes two inputs:

- the marked text of one paragraph;
- only that paragraph's errors (`problems[i].paragraph` names the paragraph).

It returns the whole paragraph again, still marked. It must use the same placeholders and must not change any other paragraph. The input draft is never changed; `run` works on a copy.

## The checks

The draft must:

1. **Follow the schema.** The draft is valid against draft.schema.json. If it is not, only the schema errors are reported.
2. **Match the plan.** `paper` is the plan's paper, and `plan_sha256` is the sha256 of the plan's canonical JSON.
3. **Have the plan's paragraphs.** It has one paragraph per plan paragraph, with the same id and section, in plan order.
4. **Have well-formed markers.** A `⟦`, `⟧`, `{N-`, `{CITE` or `{TAB` that is not part of a well-formed marker is an error. For spans:
   - every span closes with its own marker;
   - no span nests in another or overlaps it;
   - no span is empty;
   - parts are only `#1` or `#2`.
5. **Have the right spans, once each.** Each fact the paragraph plans as a sentence has exactly one span. A distributed fact uses `⟦R4#1⟧` or `⟦R4#2⟧`, in the paragraph its plan placement names. Each claim has one span in each paragraph it lists. Every other span is an error, with a message that says why:
   - an unknown id;
   - a fact of no placement in this paper;
   - a fact planned in another paragraph (with that paragraph's name);
   - a distributed fact without a part, or a part on a fact that is not distributed;
   - a table row written as a span;
   - a claim in a paragraph it does not list.
6. **Use numbers correctly.** Each `{N-k}` is defined in `numbers` and stands inside the span of its own fact (any part). Every number entry must be placed somewhere: in a span or in a table cell.
7. **Have the right numbers.** Each number entry agrees with the world:
   - the fact exists and is placed in this paper;
   - the field exists: `value`, `spread`, `change` (its value), `runs` (the study's runs), or another numeric field of the fact;
   - `value` equals the world's number;
   - `text` reads as that number, ignoring thousands commas. It may drop the sign, because the words can carry it ("18% lower"). A setup value of a `fraction` field may also be printed as a percent (0.9 as "90").
8. **Have no typed numbers.** See the next section.
9. **Cite correctly.** Each `{CITE:Px}` names a paper in this paper's `cites`. A citation fact's span holds `{CITE:}` of the paper it cites. For a distributed citation fact, one of its parts must hold it.
10. **Refer to existing tables.** Each `{TAB:Tn}` names one of this draft's tables.
11. **Have the plan's tables.** The draft's tables are exactly the tables of the plan's table placements. Each table:
    - goes with the paragraph that holds its placements;
    - has its rows in plan order;
    - has one cell per column in every row.

    In each row, the placeholders in the cells belong to the row's own fact, and one of them is the fact's `value`. Captions and cells hold no spans and no typed numbers. Captions may hold `{CITE:}` and `{TAB:}`.

### Typed numbers

A standalone number is an error in all of these places:

- in a fact span (numbers must be placeholders);
- in a claim span;
- in connecting text;
- in a table caption or cell.

A standalone number is what `text.numbers_in` finds: "16", "2019", "1,683". Digits inside a word are not standalone numbers: "p99", "GPT-4", "99th".

The one exception is a world entity's name or alias that holds a number, such as "16-core server" or "64 GB testbed". These names are blanked out before the search.

**Why connecting text gets no numbers.** Connecting text may not state facts, and a typed number there is almost always a fact the plan does not hold. A year ("since 2019") is also a statement about the world, so it is not allowed either.

Numbers written as words ("five runs") are not caught here. The verify step's blind reader catches them.

## The checked paper

```json
{
  "format": "paperbuilder.paper/1",
  "paper": "P1", "title": "Paper 1 on caching", "authors": ["A. Author1"], "year": 2015, "venue": "EuroSys",
  "plan_sha256": "...", "writer": {"model": "fake", "prompt": "paragraph_v1"},
  "status": "ok", "problems": [], "repairs": [],
  "text": "# Paper 1 on caching\n\n## Abstract\n\n...",
  "paragraphs": [{"id": "res-1", "section": "results", "attempt": 1, "start": 528, "end": 705}],
  "spans": [{"kind": "fact", "id": "R1", "part": null, "form": "sentence", "section": "results",
             "paragraph": "res-1", "level": "explicit", "questions": ["q1"], "start": 551, "end": 620}],
  "numbers": [{"placeholder": "N-1", "fact": "R1", "field": "value", "section": "results", "paragraph": "res-1",
               "start": 590, "end": 594}],
  "references": []
}
```

### The fields

- `status`: either `ok`, or `failed`. A failed paper has the problems that remain in `problems`; its `text` is `""` and its position lists are empty.
- `repairs`: the paragraphs that got their repair call. The quality report counts these.
- **Positions.** Every `start` and `end` is a character offset into `text`. It is a Python string index (Unicode code points), and `end` is exclusive. So `text[start:end]` is the exact substring. The tests check that every span's substring equals the filled text of its marked region.
- `spans`:
  - one per fact placement: one per part for a distributed fact;
  - one per claim span: one per paragraph the claim lists.

  A sentence span covers exactly the text between the markers, after filling. A table placement's span is the whole Markdown row, from the first `|` to the last `|` (form `table`, plus `table`). Each fact span carries the plan's `level` and `questions`, and each claim span its `question`. That is what facts.jsonl needs.
- `paragraphs`: where each paragraph's own text sits. Tables are not included.
- `numbers`: where each filled-in placeholder sits. This is for the number check of the verify step.
- `references`: maps each `[n]` in the text to a world paper.

### The Markdown text

- `# Title`, then one `## Heading` per section (Abstract, Introduction, Related Work, Method, Experimental Setup, Results, Ablation, Limitations, Conclusion).
- Paragraphs are separated by blank lines.
- A table follows the paragraph it belongs to. It has the line `**Table n.** caption`, then a Markdown table with the column headers. A `|` inside a cell is written as `\|`.
- Tables are numbered `Table 1`, `Table 2`, ... in reading order. `{TAB:Tn}` becomes "Table n" with that number.
- **Citations** are numbered `[n]` in order of first appearance in the text, and captions count. A `## References` list at the end has one line per cited paper: `[n] Authors. Title. Venue, Year.` A paper that cites nothing has no reference list.
- Numbers are printed with their `text`. The unit is part of the writer's words ("26.9 ms").
