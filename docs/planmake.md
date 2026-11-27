# How plans are made

`planmake.make(world, data, seed)` makes one plan per paper of `world.json` (format and rules: `docs/plan.md`).
`planmake.make_file(world_path, input_path, out_path, seed)` reads the world and the input YAML and writes the plans
as one JSON list. Everything is code; the same world, input and seed give the same plans, and another seed may give
others (paragraph order, which citations open the introduction, ties between levels, which papers overclaim when
several can).

At the end, `make` runs `plancheck.check` on its own plans. If any error is left, the world itself breaks a rule
(for example an evidence-level question whose whole answer sits in one paper's study), and `make` raises
`ValueError` with the check's messages and a fix. It never returns plans that fail the check.

## 1. Where each fact goes

| Fact | Paper | Section |
|---|---|---|
| result | the paper of its study | `results`; `ablation` for a result with `without` and for the full-approach result it is compared with (same study, setting and measure) |
| comparison | the paper of its results | with its results |
| setup | a paper whose results name the entity (about, measure or `without`); the least loaded one, ties by seed; any paper if none does | `method` when the entity is of the subject kind (the first `result.about` kind, e.g. approach) or points to it (e.g. component: part_of approach); else `experimental_setup` |
| citation | its own `paper` | `related_work`; about a quarter (`INTRO_CITE_SHARE`, seeded) of the distractor and background citations open the `introduction` instead |
| author claim fact | its own `paper` | `conclusion` |

Every evidence, distractor and background fact is placed once. The one exception: a distractor or background
comparison whose change equals the pooled change of an evidence-level compare question over two of its results is
left out, because it would state that answer in one paper (rule 9).

Sections, in the fixed order: every paper has `abstract`, `introduction` and `conclusion`. A paper with studies also
has `method` and `experimental_setup` (possibly connecting text only), `results`, and `ablation` when it holds
ablation results; half of them (`LIMITATIONS_SHARE`, seeded) get a `limitations` section of connecting text. An
ablation-only paper gets its ablation results under `results`. A paper without studies has only the sections its
facts need (usually `related_work` for its citations), so it carries distractors, background and citations.

## 2. Author claims

Claims are made for compare and best questions only. Every one of the question's papers that holds a result of the
question gets one claim (unless a world author-claim fact already speaks for that paper). Exactly
`overclaiming_papers` of them overclaim (minus overclaiming world author-claim facts). The paper's own numbers are
the question recomputed from that paper's results, as the check does.

| Op | Truthful claim | Overclaim (says more than the paper's numbers) |
|---|---|---|
| compare | `direction` = the paper's own direction | `improves` when its own study shows no_effect or worsens |
| best | the paper's best item, `over: own`; `over: all` when it is also the best known and the question is not on evidence level | the paper's best item `over: all` ("the best known") when another paper beats it |

Not used as overclaims: claiming `worsens` on an improving study, and naming a non-best item as the best of the
paper's own table. Both misread the paper rather than overstate it. Which of the papers that can overclaim do so is
chosen by seed.

If the input asks for more overclaiming papers than can overstate (for example `overclaiming_papers: 2` when only one
study is no_effect), `make` raises `ValueError` naming the papers that cannot overstate and why, and the fix: the
largest possible number, or more no_effect / worsens studies. It also refuses too few: when some papers can only
overclaim (best: one ranked item that another paper beats).

Overclaims are stated in the abstract and the conclusion; a truthful claim is stated in the conclusion and, half the
time (`ABSTRACT_SHARE`), also in the abstract.

Evidence level (rule 9): a claim for an evidence-level question never gives `studies` or `pooled_change`, and a best
claim never calls the answer's item the best known (`over: all`). For a compare question that is not on evidence
level, the most recent truthful paper sums up all studies of the question (`studies` and `pooled_change`, copied from
the answer), as a related-work summary would.

## 3. Difficulty levels

The level is per fact; a fact that serves several questions counts in each. What each level means for the writer,
and which facts may take it:

| Level | Meaning | Allowed for |
|---|---|---|
| explicit | stated plainly, names and number in one sentence or table row | every fact |
| paraphrased | stated in other words than the question uses | every fact |
| distributed | part 1 introduces the subject in an earlier section, part 2 gives the finding by reference | results, comparisons, setup facts, citations (never table rows, never author claims) |
| complex | the finding needs reading work: it is stated inside a longer sentence that ties it to another fact of the paper (a condition, a second number) | results whose study has another result in the paper, comparisons, setup facts |
| contradictory | stated correctly, next to a true statement that seems to disagree with it | results whose paper overclaims on one of the result's questions, results a citation disagrees with, results of a conflict question; citations that disagree; author-claim facts that overclaim |

Part 1 of a distributed fact goes to: `experimental_setup` for a result, `method` for an ablation result or a setup
fact of experimental_setup, `introduction` for a method setup fact or a citation.

Targets: for each question with n evidence facts, share x n per level, rounded to whole facts by largest remainder
(ties by seed). The mix is the question's `difficulty`, else `defaults.difficulty`, as the check reads it. Facts are
then given levels one by one, the most constrained first (fewest allowed levels), each taking the allowed level with
the largest remaining shortfall summed over its questions. Distractor and background facts are explicit or
paraphrased (seeded).

How close: on the example world and on pipeline worlds with all eight ops (seeds 1 to 3), every level of every
question is within 0.6 facts of share x n, which is the rounding of whole facts, and the check gives no difficulty
warning. A warning can remain when a question's facts cannot take its levels: e.g. a question whose results all sit
in tables with a high distributed share, or a contradictory share above 0.1 on a question with no overclaim,
disagreeing citation or conflict.

## 4. Tables

Results of one study in one section become a table when there are 4 or more (`TABLE_AT`), and half the time (seeded)
when there are exactly 3. Distributed results leave the table and are written as sentences; if fewer than 3 rows
(`MIN_ROWS`) remain, there is no table. A table has at most 8 rows (`MAX_ROWS`); more rows are split into near-equal
tables. Distractor and background results of the same study sit in the same table as near misses. A table paragraph
holds only its rows (the writer writes the text around the table, code makes the table), so all rows of a table come
from one study and sit in one paragraph (rule 6).

Paired compare results (two per study) stay sentences; best, list and count studies with several items get tables.

## 5. Paragraphs

A sentence paragraph holds at most 4 placements (`MAX_SENTENCES`): the writer writes one paragraph per model call,
and four facts is about what one paragraph of a real paper states. Longer runs are split into near-equal paragraphs.
The facts of one study stay together in consecutive paragraphs; studies are shuffled by seed. In a section, loose
facts (setup facts, distributed parts 1, citations) come before the study blocks. Paragraph ids are the section's
short name and a number: `abs-1`, `intro-1`, `rw-1`, `method-1`, `setup-1`, `res-1`, `abl-1`, `lim-1`,
`concl-1`. Claims name `abs-1` and the last conclusion paragraph.

## Reuse of plan.py and levels.py

The copied paper-factory modules plan papers of the old pack-based world (claims as subject-relation-object triples
and setup numbers), so they are not called here. Two ideas are kept: a "spread" fact (now `distributed`) is
introduced in an earlier section and its finding given later by reference, and an abstract does not state it
(here: the abstract holds only claims).


## Overclaims with numbers

On a compare question that is not evidence-level, the first overclaiming paper (by paper order) also sums up all studies with numbers that overstate. It counts every study as improving, and it moves the pooled change toward the better side by max(5, half its size) percentage points, staying above −100%. The plan records the difference as the claim's `gap` (claimed minus true). The plan check verifies claimed = answer + gap. The check step recomputes the answer from the world's results and verifies each claim number against it plus the gap.
