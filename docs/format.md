# Output formats

Each output file has a JSON Schema in `src/paperbuilder/formats/`. To check a file against its schema, use `formats.validate(obj, name)`. It returns a list of errors in plain words; an empty list means the file is valid.

| File | Schema | Made by |
|---|---|---|
| `solution.json` | `solution.schema.json` | solve: the facts that make each given answer true |
| `world.json` | `world.schema.json` | world step, then distractors and background |
| plans | `plan.schema.json` (see docs/plan.md) | plan step |
| drafts | `draft.schema.json` (see docs/draft.md) | write step: marked paragraph text, one draft per paper |
| checked papers | `paper.schema.json` (see docs/paper.md) | check step: final Markdown, status, exact positions |
| verdicts | `verdicts.schema.json` (see docs/verdicts.md, docs/verifyspans.md) | verify step 7a: gates and verifier per span |
| contradictions | `contradictions.schema.json` (see docs/contradictions.md) | verify step 7c: disagreements with the world and across sections |
| reader claims | `readclaims.schema.json` (see docs/readclaims.md, docs/reader.md) | verify step 7b: blind reader's claims, additions |

## solution.json

- `entities`: entity id → `{id, kind, name, fields, new}`. A named entity's id is its name. A solver-made one has the id `new:<kind>:<tag>` and `name: null`.
- `studies`: `S<n>` → `{id, question, year, runs, paper}`. `paper` holds the fields the study's paper must have.
- `results`: `{id: R<n>, study, about: {kind: entity id}, measure, value, spread, unit, without, questions}`. `spread` is the standard deviation over the study's runs. `without` names a component that was left out (an ablation), or is null.
- `questions`: for each question, whether it was solved, a message, and the answer read back from the facts.

## world.json

`world.json` adds names, papers, and every other fact to the solution. The rules every step keeps:

1. **Ids are kept.** Entity, study and result ids stay as in `solution.json`. Results become facts with their `R<n>` id; other facts get new ids (`F<n>`).
2. **Every entity has a name.** The world step names solver-made entities (`name` is never null here) and may add `aliases` (abbreviations, short forms).
3. **One study belongs to one paper,** and the study's year equals the paper's year. A paper holds at most one study per question.
4. **Citations go backwards:** a paper cites only papers from the same year or earlier.
5. **Answers still hold.** `formats.recheck(world, input)` must return `{}`: every question, recomputed from all result facts in the world (including distractors and background), still equals its given answer. Any step that adds facts must check this.
6. **Every fact has a role.**
   - `evidence` facts list the questions they serve.
   - `distractor` facts are true near misses: they say which question they aim at (`near_miss_of`) and what differs (`differs_in`, e.g. `["workload"]`, `["study.year"]`).
   - `background` facts serve no question.

Fact kinds:

| Kind | Fields |
|---|---|
| `result` | study, about, measure, value, spread, unit, without |
| `setup` | entity, field, value (e.g. a workload has 2M requests) |
| `citation` | paper, cites, result (or null), stance: agrees, disagrees or neutral |
| `author_claim` | paper, statement (op-shaped), overclaims |
| `comparison` | results (two result ids from one study), change {value, unit: "%"} |

`questions` repeats each input question with its `papers` (the question's papers) and `facts` (its evidence fact ids). Gold fields: `decimals` gives each number of the given answer with the decimals it was written with (e.g. `{"pooled_change.value": 0}`), and the answer is read as ± half a unit of that last decimal. `exact` holds the answer recomputed from the world's results at full precision. A result fact may carry `decimals`, the precision papers print its value and spread with.

The test fixture `src/paperbuilder/tests/data/world-caching-demo.json` is a valid world for `examples/caching-demo.yaml`.
