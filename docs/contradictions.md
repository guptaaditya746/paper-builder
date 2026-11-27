# Contradictions: statements that disagree with the world or with each other (verify step 7c)

One file per checked paper, `contradictions-<dataset>-<paper>.json`, with schema `src/paperbuilder/formats/contradictions.schema.json`. Code only (`src/paperbuilder/contradict.py`), no model.

**Inputs:** the world (every true fact), the plans (where facts and author claims go, which claims overclaim on purpose and by what gap), the checked papers (docs/paper.md) and the blind reader's claims per paper (docs/readclaims.md).

- `check(world, plans, papers, readclaims)` returns one result per paper, in the order of `papers`. A paper without a reader-claims file gets only the author-claim check.
- `rates(results, papers)` gives the numbers for the quality report.
- `check_files(world, plans, papers, readclaims, out_dir)` reads the files, writes one result file per paper, and returns `(results, rates)`.

## Matching words to the world

The reader writes `subject`, `measure`, `setting` and `against` as the paragraph words them. Code matches each against every world entity's name and aliases: case-blind, whole words, longest name first. A name that two entities share is never matched.

- **Subject:** the first entity named in `subject` whose kind is a result kind (approach, workload, ...). When `against` names an entity, the subject entity of the same kind is preferred. Any other entities in the subject become settings. If the subject names nothing, code falls back on the quote's `entities` when exactly one of them is of a result kind.
- **Measure:** named in `measure`, else in `subject`. If `measure` is null, it is the one measure among the quote's `entities`.
- **Setting:** entities named in `setting`. A result fits when its `about` has one of the named entities for every kind named. A component in the subject (an ablation) must be the result's `without`.

A claim is **not judged** when:
- its quote was not placed (`start` is null);
- its quote is not at `start..end` in the paper text;
- its subject matches no world entity (`counts.unmatched`);
- it has nothing a rule can check.

Each such claim is listed in `unjudged` with a reason.

## Numbers and precision

A number is read at the precision it is printed with in the claim's quote: `26.9` means 26.85 to 26.95, and `27` means 26.5 to 27.5. If the number is not in the quote, code uses the decimals of `value`. A number right after `±` or `+/-` is a spread.

## The kinds

**world_value** (error). The claim gives a number (`value`) and no world value matches it at the printed precision. What it is compared with depends on the unit:

- **Unit of the measure** (or no unit): the value or spread of every world result for that subject, measure and setting, from any study. Runs are compared if the unit says "runs". The claim passes when any of them matches.
- **`%` on a measure that is not in %** (a change, as its size): compared with these sizes:
  - (subject − against) / against × 100 of every world pair;
  - the pooled change of each compare question about the pair (both as given and exact);
  - comparison facts of those results.
- **A unit that says studies or papers** (a study count, e.g. "3 improve"): the direction says which count. Better means improves, worse means worsens, same means no_effect. It is compared with each compare question's `studies` for the pair.
- **No measure, but `measure` names a field of the subject** (e.g. `read share`): compared with the entity's field value. With unit `%`, the value × 100 also counts.
- **Any other unit** (e.g. `s` for a measure in `ms`): not judged.
- **No world value at all for the claim:** not judged. That is an invented statement, which the additions rate counts, not a contradiction.

**world_direction**. The claim says the subject is better, worse or the same as `against` on a measure.

- **Pairs.** Code finds pairs of world results from one study. The two results are equal in everything but the compared side: the about kind of the two entities, or `without` for a component.
- **Scope.** The scope is the paper's own studies when the paper has a pair. Otherwise it is all studies of the world, as for a summary claim. A related_work claim always uses all studies, because it reports other papers.
- **Noise rule.** One study's direction comes from the noise rule in facts.py: y = ln(subject / against), se = √((sd₁/m₁)² + (sd₂/m₂)²) / √runs, and the 95% interval y ± 1.96·se must lie wholly on one side of 0. Several studies are pooled by inverse variance (fixed effect) and then read with the same rule.
- **Severity.** It is an **error** when the claim gives the opposite direction. It is a **warning** when the claim gives an effect and the noise rule finds none, or the other way round.
- **Best claims.** A claim that says "better" with no `against`, or with one that names no entity ("all other policies"), is a best claim. The subject must have the best mean result on the measure and setting among its kind, either in the paper's own results or in all results. If not, it is an error.

**cross_section** (error for opposite directions or two values, warning for an effect against no effect). Two reader claims in different sections of one paper disagree:
- **Direction:** the same pair and measure, with different directions after the pair is put in one order. Their settings must be equal, or one must be empty. Example: the abstract says AdaptiveCache is better than LRU, and the results say it is worse.
- **Value:** the same subject, measure and unit, with values more than both half-units apart. Both must have the same setting. A claim with no setting is compared with every claim that has one, and is flagged only if it matches none of them. A pair whose two values are both true world values (two studies) is not flagged.

Some claims are left out of cross_section:
- related_work claims;
- spreads, runs, changes and counts;
- claims that state an intended overclaim.

**planned_claim** (error). An author claim with `overclaims: false`, from the plan or a placed world author-claim fact, that the paper's own numbers or the world contradict. This is the same rule as plancheck:
- **compare:** the direction recomputed from the paper's placed results. The `studies` and `pooled_change` must equal the question's answer, with no gap.
- **best:** the item recomputed from the paper's own results (`over: own`) or from all results (`over: all`).

After plancheck this should never happen. If it does, it is reported.

Within one claim, a number that is already a finding is not judged again by its direction.

## Intended overclaims

Every author claim with `overclaims: true` is listed in `intended`. Each entry has:
- `statement` and `gap`;
- `paragraphs`;
- `what`: how it overstates;
- `expected`: the true statement.

Intended overclaims are planted on purpose, so they are not contradictions.

A reader claim **states the intended overclaim** when two things hold. First, its `spans` include the author claim's id. Second, it says what the statement says:
- **direction:** the same direction, after the reader's subject and against are turned to the question's about and against sides;
- **change:** the claimed pooled change, at the printed precision;
- **study count:** the claimed count for that outcome;
- **best:** the claimed item.

Such a reader claim goes into the entry's `claims`. It is counted as judged and is left out of cross_section.

Some reader claims inside the span go beyond the overclaim, for example a bigger change than the claimed number (true value + gap). Some reader claims say the same words outside the overclaim's spans. Both are judged against the world like any other claim. A finding inside the span says it "goes beyond" the intended overclaim.

## Rates

`rates(results, papers)` counts these, with exact binomial (Clopper-Pearson) 95% intervals:
- papers with at least one finding (`papers_with_contradiction`), and papers with at least one error;
- findings per paper, by kind and by severity;
- intended overclaims and the reader claims that state them, counted separately;
- the share of reader claims that were judged, and the share that matched no entity.

`results` holds one result per paper of `papers`.

## Example

The hand-written controls in `src/paperbuilder/tests/data/x-readclaims-caching-demo-P1-*.json` (with their papers `x-paper-…`) each plant one problem. The reader-claims file for the example paper P1 has no findings.

| control | findings |
|---|---|
| value: results print 62.9 ms for AdaptiveCache (world: 26.9) | world_value |
| reversed: abstract says AdaptiveCache raises p99 latency, results compare it as better | world_direction (abstract), cross_section (abstract vs results, abstract vs conclusion) |
| conclusion: AdaptiveCache worsens p99 latency | world_direction (conclusion), cross_section (abstract vs conclusion) |


## Linking reader claims (27 Nov 2026)

A reader claim is judged only when it is linked to the world. There are three ways, recorded in `counts.linked_by`:
- **words:** its subject words name a world entity, by name or alias.
- **plan:** it sits wholly inside one planted result or comparison span, but names its subject only by reference ("the approach introduced in the setup section"). The plan says which fact the span states, so the claim takes that fact's subject, and also its measure and setting where the claim names none.
- **citation:** its quote holds a reference "[n]", which is linked to the cited paper. Its stance is checked by the span verifier, not here.

`rates()` reports the linked share next to the judged share, and report.html shows it next to the contradiction count.

## world_setting (categorical claims)

A reader claim is checked against the paper's own setup only when all of these hold:

- It is not in related work.
- It is not a citation claim.
- Its sentence is about the paper's own work: "we", "our", "this paper / study / work / section", "used here", and
  similar words.

Its quote is then compared with the paper's studies (docs/studies.md):

- **Setting:** every workload and condition it names. This is skipped when the quote cites a work with `[n]`,
  because it may describe that work's setup.
- **Study kind:** lab, simulation or deployment, found with `studies.kinds_in`. Not judged in limitations (they say what the study does not cover) or after a negation in the same sentence.
- **Runs:** "N runs / repetitions / trials".
- **Year:** a year from 1900 to 2099.

A mismatch is an error finding. A claim that names any of these counts as judgeable even when it is right. A claim
linked only this way is counted under `linked_by.setup`.

## Study-kind words must describe the paper's own study

- **What counts:** a word such as "deployed", "production" or "simulator" counts only when an own-work word ("we", "our", "this study") stands at most 10 words before it.
- **What does not count:** the word does not count when it describes something else:
  - "-like" follows it, as in "production-like trace";
  - a noun such as systems, trace, workload or services follows it;
  - a word such as widely, commonly, many or real-world comes before it.
- **Number words:** a reader claim whose number is written as a word ("two measures") is not judged as a measured value.
