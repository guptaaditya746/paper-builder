# Sample output

These files are a small part of one real build of [`input.yaml`](input.yaml), the caching demo. Haiku wrote, verified and read the papers through the Claude gateway. Its report says "verifier is the same model as writer".

The files were copied from the build without new model calls by `scripts/make_sample_output.py`.

| File | What it shows |
|---|---|
| [`input.yaml`](input.yaml) | What the user writes: the schema, named entities and three questions with their answers (compare, best, absent). |
| [`questions.json`](questions.json) | The questions with their gold answers. `answer` holds the answer at the precision the user wrote, `exact` the exact value, and `facts` the facts each answer needs. |
| [`report.html`](report.html) | The quality report of the whole build (10 papers). It gives fact recall, writer precision, reader coverage, contradictions, repairs and cost, with exact 95% intervals. Download it and open it in a browser. |
| [`plan-P1.json`](plan-P1.json) | The plan of paper P1. It lists every fact by section and paragraph with its difficulty level; R1 is split into part 1 and part 2. |
| `P*/paper.md` | The final paper as a reader of the benchmark sees it. |
| `P*/paper.marked.md` | The same text with every planted span between its markers, such as ⟦R1#1⟧ … ⟦/R1#1⟧, at the exact positions recorded in the build. |

## The three papers

- **[P1](P1/paper.marked.md): a distributed fact.** Result R1 is split in two:
  - Part 1, in the experimental setup, names the subject and its setting: "We measure AdaptiveCache on the Grozos trace and judge it by its p99 latency on a 24-core VM".
  - Part 2, in the results, gives the number without naming the subject: "The approach introduced in the experimental setup section reached a p99 latency of 26.9 ms (± 2.2 ms)…".

  A reader must join the two parts.
- **[P4](P4/paper.marked.md): an overclaim.**
  - Claim C1 in the abstract and conclusion says AdaptiveCache gives lower p99 latency than LRU. P4's own numbers do not show that.
  - This is planned: the input asks for one overclaiming paper, and the plan marks C1 as `overclaims: true`.
  - Fact R7 is written at the "contradictory" level ("However, AdaptiveCache reached a p99 latency of 56.5 ms…").
  - The contradiction check lists the overclaim as intended, not as an error.
- **[P10](P10/paper.marked.md): a conflict between papers.** P10 cites two other papers and disagrees with both (facts F13 and F14, stance "disagrees"). The span verifier checks the cited paper's number and the stance words by code.

  The demo has no question with the `conflict` op. For that op, see `examples/cs-*.yaml`.

## 6-page papers

[`6-pages/`](6-pages/) holds the same three papers (P1, P4, P10) from a build of the same input with `pages: 6`, in the same files.

- **The planted facts are unchanged:** the same facts, levels and markers.
- **What the writer adds:** it fills each section to its word budget from real CS papers (`docs/length.md`) with free prose: motivation, how the approach works, discussion.
- **Length:** each paper has 5,300 to 5,700 words.
- **Facts:** only 1 to 4% of the text is inside markers.

Two things to keep in mind when reading:

- The method sections repeat themselves: about 2,400 words describe an approach the world says little about.
- The report counts no contradictions. P3 was written again after free method and setup paragraphs got the study's kind, workload and hardware as context: before, its prose said the study used "a cache simulator" although it was a lab study (4 contradictions). The other nine papers were written before that change.
