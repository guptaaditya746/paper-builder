# The write step

`write.draft(plan, world, writer, settings=None)` turns one paper's plan into a draft (docs/draft.md): marked
paragraph text, one writer call per plan paragraph. Code makes everything that must be exact; the writer only
words the paragraph around it. The result passes `formats.validate(d, "draft")`, or `draft` raises `ValueError`.

- `draft_all(plans, world, writer, settings=None)`: one draft per plan, in plan order.
- `draft_files(plans_path, world_path, out_dir)`: writes `draft-<dataset>-<paper>.json` with the fake writer.
- `requests(plan, world, settings=None)`: the paragraph requests, the numbers table and the tables, without writing.

## What code makes

**Numbers.** One placeholder per number a fact needs, numbered `N-1`, `N-2`, ... in reading order (paragraphs in
plan order; in a paragraph, sentence facts in placement order, then table rows, then claims). Each entry has the
fact, the field, the value and the printed text.

| Fact kind | Fields |
|---|---|
| result | `value`, `spread`; `runs` the first time a result of that study is stated in a sentence (a table row always has its own `runs`) |
| comparison | `change`: the size of the change; the statement says `lower` or `higher` |
| setup | `value`, when it is a number (a text value is written in words) |
| plan claim with `studies` / `pooled_change` | `studies.improves`, `studies.no_effect`, `studies.worsens`, `pooled_change` (size; direction in words). `fact` is the claim id (`C1`). |

The printed text keeps the value's own decimals (a whole number prints none: 1683.0 is `1683`), capped at six
significant digits against float noise, with thousands separators from 10,000 on (`2,000,000`; not for years).

A distributed fact's numbers go in part 2; part 1 only introduces the subject. When a fact is a table row, its
numbers are in the row.

**Tables.** One per `table` id of the paper's `table` placements, attached to the paragraph that holds the rows.
Columns: one label column per `about` key that differs between the rows (or the subject's kind for a single row),
`Variant` when `without` differs, `Measure` and `Unit` when measures differ; then the value (`<Measure> (<unit>)`),
`SD` and `Runs`. Cells hold the row fact's placeholders. The caption names the measure and the fixed setting; it has
no markers and no numbers. The paragraph refers to the table with `{TAB:T1}`.

**Citations.** Every paragraph may cite the papers in the paper's `cites`, as `{CITE:P3}`. A citation fact's span
holds the reference of the paper it cites; a citation fact to a paper outside `cites` is an error.

**Statements.** Each fact placement gets a plain-word statement with entity names and placeholders, e.g.
`AdaptiveCache, p99 latency on CDN edge trace, 16-core server: {N-1} ms ± {N-2} ms over {N-3} runs`. Part 2 of a
distributed fact refers back instead of naming the subject (`the approach introduced in the experimental setup
section, ...`). Claims (plan author claims and world author-claim facts) are worded from their op-shaped statement:
`AdaptiveCache gives lower p99 latency than LRU`.

## The paragraph request

`ParagraphRequest` holds exactly what one call needs and is serializable (`to_json`, `from_json`):

- `paper`, `title`, `section`, `paragraph`, `position` (where the paragraph sits and what came before);
- `facts`: per placement, `marker` (`R3`, or `R4#1` / `R4#2`), `fact`, `kind`, `level`, `part`, `subject`,
  `statement`, `how` (the level's instruction; aliases for paraphrased facts), `numbers`, `citations`;
- `claims`: the plan claims this paragraph states: `id`, `statement`, `numbers` (the same placeholders in every
  paragraph that states the claim);
- `citations`: `ref`, `paper`, `title`, `year` for each paper the paper cites;
- `tables`: `ref`, `id`, `caption`, `rows` (fact ids);
- `style`: the style targets;
- `rules`: the output rules (`write.RULES`).

## Writers

`Writer` is a protocol: attributes `model` and `prompt`, and `write(request) -> str`, the marked paragraph text.

`FakeWriter` (model `fake`) is deterministic: the section's opener sentence, a pointer to each table, each fact's
statement in its markers (with a lead such as "However," for contradictory facts), each claim in its markers, and in
the introduction and related work one neutral pointer to an allowed citation. It follows every marker rule, so the
whole pipeline runs without a model.

## The prompt

`prompts/paragraph_v1.md` is the real writer's prompt: the task, the input fields, the output, the rules, three
examples (normal; confusing: a distributed part 2, a contradictory fact, a citation fact, a table and digits in
names; missing information: no numbers and no citations given) and the request. `render_prompt(request)` fills in
the rules as a numbered list and the request (every field except `rules`) as JSON. A behaviour change makes a new
file (`paragraph_v2.md`); the old one stays. The tests check that every example's input is a valid request and its
output follows the rules.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `sentence_words` | `[15, 30]` | range of words per sentence to aim for |
| `cites_per_100_words` | `1.0` | citations per 100 words, where the paragraph may cite |

Unknown settings are an error. The writer receives them in `style`; the fake writer ignores them.
