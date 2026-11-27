# Plans

A plan says, for one paper of `world.json`, where every fact goes and what the authors conclude. The writer then writes one paragraph per model call from it. The schema is `src/paperbuilder/formats/plan.schema.json`. The check is `plancheck.check(world, plans, data)`, where `data` is the input file (for the difficulty mix). It returns problems in plain words, each with where, what and a fix, as lint does. Errors stop the build; warnings do not.

An example: `src/paperbuilder/tests/data/d-plans-caching-demo.json`, a valid plan set for the example world.

## The format

```json
{
  "format": "paperbuilder.plan/1",
  "paper": "P2",
  "sections": [
    {"name": "related_work", "paragraphs": [
      {"id": "rw-1", "placements": [{"fact": "F2", "form": "sentence", "level": "explicit", "questions": []}]}]},
    {"name": "experimental_setup", "paragraphs": [
      {"id": "setup-1", "placements": [{"fact": "R4", "form": "sentence", "level": "distributed", "questions": ["q1"], "part": 1}]}]},
    {"name": "results", "paragraphs": [
      {"id": "res-1", "placements": [
        {"fact": "R3", "form": "sentence", "level": "explicit", "questions": ["q1"]},
        {"fact": "R4", "form": "sentence", "level": "distributed", "questions": ["q1"], "part": 2}]}]},
    {"name": "conclusion", "paragraphs": [{"id": "concl-1", "placements": []}]}
  ],
  "author_claims": [
    {"id": "C1", "question": "q1", "statement": {"op": "compare", "direction": "improves"},
     "overclaims": false, "paragraphs": ["concl-1"]}
  ]
}
```

- **paper**: the world paper this plan is for.
- **sections**: in the fixed order abstract, introduction, related_work, method, experimental_setup, results, ablation, limitations, conclusion. A section the paper does not have is left out; a section that is there has at least one paragraph. Each name appears at most once.
- **paragraphs**: an `id` (unique within the plan) and `placements`, in the order the paragraph states them. A paragraph with no placements is connecting text only.
- **placement**: one fact in one paragraph.
  - `fact`: a fact id of the world.
  - `form`: `sentence`, or `table` (a row of a table that code makes; `table` then names it: `T1`, `T2`, ...). The table goes with the paragraph that holds its rows.
  - `level`: explicit, paraphrased, distributed, complex or contradictory.
  - `questions`: the fact's questions, copied from the world (empty for distractor and background facts).
  - `part`: only for distributed: 1 introduces the subject, 2 gives the finding by reference.
- **author_claims**: the authors' conclusions. Each has an `id` (`C1`, ...), the `question`, an op-shaped `statement`, `overclaims` (true: it says more than the paper's own numbers show), and the `paragraphs` that state it (for example the abstract and the conclusion). Claims exist only for compare and best questions.
  - compare: `{op: compare, direction}`: the direction of this paper's own studies (improves, no_effect, worsens). Optional `studies` (counts) and `pooled_change` sum up all studies of the question, as in a related-work summary.
  - best: `{op: best, item, over}`: `item` is the best of the paper's own results (`over: own`) or of everything known (`over: all`).
  - `gap` (optional, only on an overclaim that gives numbers): claimed minus true, per number: `{pooled_change: points, studies: {improves: +1, no_effect: -1, worsens: 0}}`. The study-count gap adds up to 0. The gap must overstate: more improving studies, and a pooled change moved toward the better side. A truthful claim has no gap.

## The rules

The schema comes first: if any plan breaks it, only the schema errors are reported, because the other rules read its fields.

1. **Papers.** One plan per paper of the world: no paper missing, none twice, no unknown paper.
2. **Ids.** Every fact id and question id is in the world. A placement's `questions` equal the fact's questions. Paragraph and claim ids are unique within a plan, and a claim's paragraphs exist. Sections keep the fixed order.
3. **Once.** Every evidence fact is placed exactly once in all plans together. Distractor and background facts are placed at most once. A distributed fact counts as one placement in two parts.
4. **The right paper.** A result goes only in the paper that holds its study. Also: a comparison goes in the paper of its results; a citation and a world author claim go in their own `paper`. Setup facts may go in any paper.
5. **Distributed.** Exactly two placements, both distributed, parts 1 and 2, in two different sections of the same paper.
6. **Tables.** Only result facts go in tables. All rows of one table come from one study and sit in one paragraph.
7. **Claims.** The claim's question is a compare or best question, the statement has the question's op, and the paper is one of the question's papers. Claims include the plan's `author_claims` and any world author-claim fact the plan places (once per question it serves).
8. **Overclaims.** Exactly `overclaiming_papers` of the question's papers carry a claim for it with `overclaims: true`. Each claim is checked against the paper's own numbers: the results placed in that paper, read with the same rules as the solver (the 95% noise rule in facts.py).
   - compare: the paper's own direction is the compare op recomputed from its own results. A claim overstates when its direction differs from that and is not no_effect (it claims an effect the numbers do not show). A claim that is not marked as an overclaim must match the paper's own direction. Given `studies` or `pooled_change` must equal the question's answer plus the claim's `gap` (no gap for a truthful claim; an overclaim's gap must overstate).
   - best, `over: own`: true when the item is the best of the paper's own results; otherwise it overstates.
   - best, `over: all`: true when the item is the best of all results in the world; otherwise it overstates.
   - A claim marked `overclaims: true` that does not overstate is an error, and so is an unmarked claim that does.
9. **Evidence level.** For a question with `evidence_level: true`, no single paper states the final answer. A paper states it when any of these holds:
   - the op recomputed from that paper's placed results alone gives the whole given answer. For compare this means the study counts and the pooled change, so the paper holds every study of the question. For best it means the item and its margin over the second, so the paper holds both the item and the second;
   - for ops without a recompute yet (trend, list, count, conflict): the paper holds every evidence fact of the question;
   - compare: a claim for the question in that paper gives `studies` or `pooled_change`, or the paper holds a comparison fact of two of the question's results whose change equals the given pooled change;
   - best: a claim for the question in that paper names the answer's item with `over: all`.

   A claim with only its own direction ("AdaptiveCache reduces latency") does not state a compare answer: the answer is the study counts and the pooled change.
10. **Difficulty mix (warning).** For each question, its placed evidence facts are counted per level (a distributed fact once). The mix is the question's `difficulty`, else `defaults.difficulty`. For each level, the count may differ from share × facts by at most max(1, 10% of the facts). For 8 facts and a share of 0.4 (3.2 facts), 3 to 4 explicit facts pass.

    This is a warning, not an error. Questions have few facts (4 to 10), so a mix of tenths often cannot be met exactly. A level that is off does not make any answer wrong. The report shows the real mix.
