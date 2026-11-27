# Ops: the answer types

Every question's `answer` names one **op**. The op fixes the answer's shape, so answers are never free text. For each op this page gives:

- **Needs:** what the question's `about` must fix, and the op's own keys.
- **Answer:** the fields the answer must have.
- **Recompute:** how the tool checks the answer from the facts it made. After solving, every answer is recomputed this way and must equal what you wrote.

The examples use the systems schema from the README:

- kinds: `approach`, `component`, `workload`, `condition`, `measure`, plus the built-in `study` and `paper`
- `result.about: [approach, workload, condition]`, `result.measure: measure`
- measures: p99 latency (ms, lower is better), throughput (req/s, higher is better), energy per request (mJ, lower is better)

**Precision.** The precision you write is the precision papers report and gold uses. `-18` means −18 ± 0.5 (from −18.5 to −17.5); `-18.50` means −18.50 ± 0.005. Lint prints this for every number in an answer. The solver accepts any value that rounds to what you wrote. Papers print the number with your decimals (`12.40` stays `12.40`), and gold keeps both your value and the exact value recomputed from the facts.

In `about`, a kind takes a name (`approach: LRU`), field values (`study: {year: 2019}`), or several names that say how they combine: `{all: [A, B]}` (each of these) or `{any: [A, B]}` (one of these). A bare list is rejected.

Words used below:

- A **result** is one number: one approach, workload and condition on one measure, in one study.
- **Better** follows the measure: for latency, lower is better; for throughput, higher is better.
- **Change** is `(about side − other side) / other side × 100`, in %.

## compare

Does one side do better than the other?

- **Needs:** `about` fixes the measure and one side. `against` lists the fields that differ on the other side. Every field not in `against` is the same on both sides. `against` may use a `result.about` kind or the built-in `without` (a component left out: an ablation).
- **Answer:** `studies: {improves, no_effect, worsens}` (counts of studies), `pooled_change: {value, unit: "%"}`, optional `direction`.
- **Recompute:** a study's change is the log ratio y = ln(about side / other side). Its noise comes from the reported spreads (standard deviations) and runs: se = √((sd₁/m₁)² + (sd₂/m₂)²) / √runs. The study *improves* (or *worsens*) when the whole 95% interval y ± 1.96·se lies on the better (or worse) side of 0; otherwise it is *no_effect*. The pooled change is the inverse-variance average of the studies' y, written as a percent: (eʸ − 1) × 100. Only results of the same measure, unit and setting are pooled. `direction` is improves, no_effect or worsens when all studies agree, else mixed.
- **Solver limits:** one study per paper; a study's change is at most 3× either way. If the given pooled change cannot come from the given study outcomes, the solver rejects it with the exact range they can reach (computed, not sampled).

```yaml
- id: q1
  text: "Does AdaptiveCache reduce p99 latency compared with LRU?"
  about: {approach: AdaptiveCache, measure: p99 latency}
  answer:
    op: compare
    against: {approach: LRU}
    studies: {improves: 3, no_effect: 1, worsens: 0}
    pooled_change: {value: -18, unit: "%"}
```

The papers will contain 4 studies, each with paired AdaptiveCache and LRU results on the same workload and condition: 3 where AdaptiveCache is clearly faster, and 1 where the gap is within noise. Pooled, the change is −18%. The direction (left out here) is derived as `mixed`.

Ablation example: `against: {without: admission filter}` with `studies: {improves: 2, no_effect: 0, worsens: 0}` and `pooled_change: {value: -9, unit: "%"}`. This means the full approach has 9% lower latency than the same approach without its admission filter.

## best

Which item is best on a measure?

- **Needs:** `about` fixes the measure (and anything else held equal, e.g. the workload). `among` names the kind to rank.
- **Answer:** `item` (a name), `margin_over_second: {value, unit: "%"}`.
- **Recompute:** take the results matching `about` for every entity of the `among` kind (the mean, if one has several), pick the best by the measure's direction, and compute its margin over the second best: (best − second) / second × 100 when higher is better, (second − best) / second × 100 when lower is better.
- **Solver:** 3–5 items. With `evidence_level: true`, the results are split over two studies so that the best and the second are never in the same paper.

```yaml
- id: q2
  text: "Which approach has the highest throughput on the read-heavy workload?"
  about: {workload: read-heavy trace, measure: throughput}
  answer: {op: best, among: approach, item: AdaptiveCache, margin_over_second: {value: 6, unit: "%"}}
```

The papers will report throughput on the read-heavy trace for AdaptiveCache and at least two other approaches. AdaptiveCache is highest, 6% above the next one.

## lookup

What value was reported for one result?

- **Needs:** `about` picks exactly one result: the measure, and enough fields that only one result matches (often a study year).
- **Answer:** `value`, `unit`, optional `spread` (± over runs).
- **Recompute:** find the one matching result and read its value. Lint warns if `about` could match more than one result.

```yaml
- id: q4
  text: "What p99 latency did the 2021 study report for AdaptiveCache on the read-heavy trace?"
  about: {study: {year: 2021}, approach: AdaptiveCache, workload: read-heavy trace, measure: p99 latency}
  answer: {op: lookup, value: 12.4, unit: ms, spread: 0.6}
```

The papers will contain one 2021 study with the result 12.4 ms ± 0.6 for AdaptiveCache on the read-heavy trace.

## trend

How did a result change over time?

- **Needs:** `about` fixes everything except time. `over` is the field that orders the results (default: `study.year`).
- **Answer:** `direction` (rising, falling, flat), `from`, `to` (years).
- **Recompute:** order the matching results by `over` (two results with the same `over` value make the order unclear, and the answer does not hold). The total change is the log ratio y = ln(last / first); its noise comes from the two results' spreads and their studies' runs: se = √((sd_first/m_first)²/runs_first + (sd_last/m_last)²/runs_last), the same rule as compare (with equal runs it is compare's se). The total change is *beyond noise* when the 95% interval y ± 1.96·se does not contain 0, i.e. |y| > 1.96·se, and *within noise* otherwise. rising (falling) means every step between neighbouring results goes up (down) in value and the total change is beyond noise; flat means the total change is within noise, whatever the steps do; anything else is mixed. `from` and `to` are the first and last `over` values (years).
- **Solver:** one study per paper, `papers_per_question` points (at least 2), each in its own year: `from`, `to`, and distinct years between them, so `to − from + 1` must be at least the number of points. `over` may be `study.year` or `paper.year`; about must not fix the year. All points share one setting, and no result of another question may match about. rising / falling: the total change is 15% to 3× and at least 1.2 × 1.96·se, split into uneven steps; flat: the last point lies within 0.5 × 1.96·se of the first. If random numbers fail, the least-noise trend (spread 2%, most runs) over the measure's range is used; a range so narrow that even this stays within noise is rejected.

```yaml
- id: q5
  text: "How did the best reported p99 latency on the read-heavy trace change from 2016 to 2024?"
  about: {workload: read-heavy trace, measure: p99 latency}
  answer: {op: trend, direction: falling, from: 2016, to: 2024}
```

The papers will contain studies from 2016 to 2024 whose results on the read-heavy trace fall step by step.

## list

Which items match?

- **Needs:** `about` sets the filter. `of` names the kind to list.
- **Answer:** `items` (names, any order).
- **Recompute:** collect the distinct entities of the `of` kind that appear in results matching `about` (`of` may also be the measure kind: the results' measures).
- **Solver:** one result per item that no other question's results already add, spread over up to `papers_per_question` studies. If about names no measure, the results use the first known measure: the base schema's first, or, without a base, the first one the input names. Rejected when other questions' results already add an item that is not listed.

```yaml
- id: q6
  text: "On which workloads has AdaptiveCache been evaluated?"
  about: {approach: AdaptiveCache}
  answer: {op: list, of: workload, items: [read-heavy trace, mixed trace, scan-heavy trace]}
```

The papers will report AdaptiveCache results on exactly these three workloads and no others.

## count

How many items match?

- **Needs:** `about` sets the filter. `of` names the kind to count (`study` and `paper` are allowed).
- **Answer:** `n`.
- **Recompute:** count the distinct entities of the `of` kind in results matching `about`. `study` counts distinct studies; `paper` also counts distinct studies, because a paper holds at most one study per question. `n` may be 0.
- **Solver:** adds as many new entities (or, for `study` / `paper`, studies; for the measure kind, known measures) as are missing after the results of other questions, one result each, spread over up to `papers_per_question` studies. The measure is picked as for list. Rejected when other questions' results already give more than `n`, or when fewer measures are known than `n`.

```yaml
- id: q7
  text: "How many studies compared AdaptiveCache with LRU on p99 latency?"
  about: {approach: {all: [AdaptiveCache, LRU]}, measure: p99 latency}
  answer: {op: count, of: study, n: 4}
```

The papers will contain exactly 4 studies that report p99 latency for both AdaptiveCache and LRU.

## conflict

Which two results disagree?

- **Needs:** `about` picks one result setting reported by more than one study.
- **Answer:** `values`: the two disagreeing results, `[{value, unit}, {value, unit}]`. Optional `cited: true` makes one of the two papers cite the other as disagreeing.
- **Recompute:** find the pairs of matching results from different studies with the same setting, measure and unit whose 95% intervals value ± 1.96·spread/√runs do not overlap. Exactly one such pair must exist, and its values are the answer.
- **Solver:** two studies report the two values in one setting. Their spreads (2–10% of the value) and runs are chosen so the gap is at least 1.3 times the sum of the half-widths; if that fails, spread 2% and the most runs are used. Values so close that even that overlaps are rejected with the gap they need. `cited` is left to the world step.

```yaml
- id: q8
  text: "Which reported p99 latencies of AdaptiveCache on the scan-heavy trace disagree?"
  about: {approach: AdaptiveCache, workload: scan-heavy trace, measure: p99 latency}
  answer: {op: conflict, values: [{value: 9.8, unit: ms}, {value: 21.5, unit: ms}], cited: true}
```

Two papers will report the same setting as 9.8 ms and 21.5 ms; the later paper cites the earlier one and says it disagrees.

## absent

The papers must not answer this.

- **Needs:** `about` describes what is missing.
- **Answer:** nothing.
- **Recompute:** no result, setup fact or author claim matches `about`. The world still contains near misses (the same study reporting other measures, other studies reporting this measure), so the question is not trivially empty.

```yaml
- id: q3
  text: "What energy use per request did the 2019 study report?"
  about: {study: {year: 2019}, measure: energy per request}
  answer: {op: absent}
```

The papers will contain a 2019 study that reports latency and throughput but not energy, and energy results from other years.

## Adding an op (plugin)

An op is a Python class registered under the entry point group `paperbuilder.ops`. It has three parts:

- the documented answer shape, which lint checks;
- a solver, which turns the answer into facts;
- a recompute function, which turns facts back into the answer.

A build fails if recompute does not return the given answer.
