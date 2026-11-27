# Drafts: the write step's output

A draft is one paper as the writer wrote it, before the check step. The writer writes it from the paper's plan, one model call per paragraph. Its schema is `src/paperbuilder/formats/draft.schema.json`.

The check step reads a draft together with its plan and the world. It then:

- checks the markers;
- fills in the numbers and citations;
- strips the markers;
- records where every fact ends up, by exact character position.

Example: `src/paperbuilder/tests/data/draft-caching-demo-P1.json` (paper P1 of the example world, written from its plan in `d-plans-caching-demo.json`).

## Fields

- `paper`: the world paper.
- `plan_sha256`: the sha256 of the plan's canonical JSON, i.e. `json.dumps(plan, sort_keys=True, separators=(",", ":"))`. It ties the draft to the exact plan it came from.
- `writer`: the model id (`fake` in tests) and the prompt name and version.
- `numbers`: placeholder → `{fact, field, value, text}`. Code makes these before writing, one per number the paragraph's facts need (a result's value, spread and runs; a comparison's change; a setup value). The writer only places them. `text` is the printed form, without the unit.
  - **Changes are sizes.** A comparison's change and a pooled change are stored and printed as their size (`value` ≥ 0); the direction is in words ("18% lower"). The sign stays in the world and the plan.
  - **Numbers of a claim.** A number may belong to a plan claim (`fact: "C1"`): its study counts (`studies.improves`, `studies.no_effect`, `studies.worsens`) or its `pooled_change`. It may appear only inside that claim's `⟦C1⟧` span, and the same placeholder is used in every paragraph that states the claim. The check step recomputes the question's answer from the world's results. A truthful claim's numbers must equal it; an overclaim's must equal it plus the plan's `gap` (docs/plan.md).
- `paragraphs`: one per plan paragraph, in plan order. Each has `id`, `section`, the marked `text`, and `attempt` (1 for the first writing, 2 after one repair call).
- `tables`: made by code, never by the writer. A table belongs to the paragraph whose `table` placements are its rows. It has a marked caption, column headers, and one row per result fact, with numbers as placeholders.

## Markers in the text

| Marker | Meaning | Rules |
|---|---|---|
| `⟦R3⟧ … ⟦/R3⟧` | the span that states fact R3 | Each fact the paragraph plans appears exactly once. No unknown ids. Spans do not nest or overlap. |
| `⟦R4#1⟧ … ⟦/R4#1⟧`, `⟦R4#2⟧ … ⟦/R4#2⟧` | the two parts of a distributed fact | Part 1 introduces the subject; part 2 gives the finding by reference. Each part sits in the paragraph its plan placement names. |
| `⟦C1⟧ … ⟦/C1⟧` | the span that states the plan's author claim C1 | Appears in each paragraph the claim lists. |
| `{N-17}` | a number from `numbers` | Only inside a span of its own fact (any part) or claim. Every number in a span is a placeholder; no digits are typed, except inside entity names such as "16-core server". |
| `{CITE:P3}` | a citation of paper P3 | P3 must be in this paper's `cites`. A citation fact's span holds a `{CITE:…}` of the paper it cites. |
| `{TAB:T1}` | a reference to table T1 | T1 is one of this draft's tables. |

Text outside spans is connecting text. It may name entities, but it may not state facts about them (no numbers, results, comparisons or claims). The check step tests what code can test here; the blind reader in the verify step catches the rest.

Ids are disjoint: fact ids come from the world (`R<n>`, `F<n>`), claim ids from the plan (`C<n>`).

## Example paragraph

Plan placements in `res-1`: R1 (explicit) and R2 (paraphrased).

```
On the CDN edge trace, ⟦R1⟧AdaptiveCache reached a p99 latency of {N-1} ms (± {N-2} ms over {N-3} runs)⟦/R1⟧,
while ⟦R2⟧the recency-based LRU policy needed {N-4} ms (± {N-5} ms) for the same requests⟦/R2⟧.
```

After the check step: "On the CDN edge trace, AdaptiveCache reached a p99 latency of 26.9 ms (± 2.2 ms over 5 runs), while the recency-based LRU policy needed 53.7 ms (± 3.2 ms) for the same requests."

R1 and R2 are each recorded with their exact character positions.
