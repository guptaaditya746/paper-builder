# Distractors and background facts

`distract.add(world, data, seed)` runs after the world step. It returns a new `world.json` with two kinds of true
facts added, and leaves every answer as it was (`formats.recheck(world, data) == {}`).

## The near-miss rule

A question **fixes** some dimensions: every key of its `about`, that is a result kind (`approach`, `workload`, ...),
the measure, `without`, and each field of `study` or `paper` (written `study.year`, `paper.venue`). A compare question
has two sides: its `about`, and the other side (`about` with the `against` keys replaced).

A **distractor** is one result fact that

- misses at least one side in **exactly one** fixed dimension and matches all its other fixed dimensions, and
- fully matches no side, so the question never reads it.

`differs_in` names that one dimension; `near_miss_of` names the question.

A distractor is made from a **base**: one of the question's evidence results, copied with one dimension changed:

| Dimension | Change |
|---|---|
| a kind, e.g. `workload` | another entity of that kind (e.g. the same approach on another workload) |
| the measure | another measure, with a new value in its range |
| `without` | another component left out |
| `study.year` (or a `paper` field) | the result is placed in a study whose year (field) differs |

Dimensions the question does not fix are not dimensions. For example, q1 of the caching demo fixes no workload, so an
AdaptiveCache-vs-LRU pair on another workload would be read by q1 and pooled; it is not a near miss.

A question without evidence results (an `absent` question) gets a base that would answer it: its `about`, with the
kinds it leaves open copied from an existing result. Its near misses are then, as `docs/ops.md` asks: the asked study
(same year) reporting another measure (`differs_in: [measure]`), and other studies reporting the asked measure
(`differs_in: [study.year]`).

## The guard

Every candidate fact is applied to the world's facts and every question is recomputed exactly as `formats.recheck`
does. A candidate that changes any answer, that is not a near miss in its declared dimension, or that repeats a
setting already reported in its study, is dropped. If a dimension cannot be used without changing another question's
answer (e.g. a lookup's other-year result that a `best` question would also read), it is skipped, and a warning says
how many distractors were made. Questions whose op cannot be recomputed yet are protected by dropping any fact that
matches their `about`.

## What counts as a statement

Every fact in `world["facts"]` is one statement: results, setup facts, citations, author claims and comparisons.
The background share is `background facts / all facts`, counted after the distractors are added. Background facts
are added until it is at least `defaults.background_share` (the smallest number that reaches it).

Background facts are:

- results on a measure no question asks about (any measure if every one is asked), about entities no question names
  (when there are such), never matching any question;
- setup facts: one numeric or choice field of an entity (the value it already has, or a new one inside the field's
  range, which is then also written into the entity).

## Numbers, placement, names

- Values lie inside the measure's range, shown with `facts.report_decimals`; spreads are 2–10% of the value
  (`ops.sd_for`). A distractor that keeps its base's measure stays within 3–15% of the base value.
- New results go into a study made for no question (`question: null`), one per paper at most, `S<n>` continuing the
  numbering, with the paper's year. Papers are tried in this order: the question's papers that hold no study for that
  question, then the others; within each group, the one with the fewest added facts first.
- Entities: an entity already in the world first, then one named in the input or its base schema (added with
  `aliases: []`). Only when a kind has no other entity is one invented: id `new:<kind>:c<n>`, name `<Kind> <Letter>`
  (e.g. `Workload B`), the first that clashes with no name or alias. The world step owns real naming.
- New facts get ids `F<n>`, continuing the numbering.
- Same input and seed give the same world; another seed gives other choices.

Not made yet: ablation background facts, citation or author-claim distractors, and distractors for a kind fixed by
field values (`workload: {read_share: 0.9}`) of a question without evidence.
