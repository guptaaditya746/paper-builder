# Paper length

Set the length in pages: `defaults.pages: 6` for every paper, or `pages:` on a question for the papers of that question (a paper serving several questions takes the largest). Without `pages` a paper keeps its natural length, with only the facts the questions need.

## Where the budget comes from

`paperbuilder.lengths.measure` reads the 250 real CS papers in `realism_dir`. It sorts each top-level heading into one of our sections and counts the words of body paragraphs. The result is kept in `src/paperbuilder/packs/targets/length-cs.json`, so a build does not need the raw texts.

| Section | Share of body words | Median paragraph (words) |
|---|---|---|
| Introduction | 13% | 89 |
| Related work | 9% | 82 |
| Method (and every heading we cannot place) | 53% | 65 |
| Experimental setup | 3% | 73 |
| Results | 15% | 73 |
| Discussion | 4% | 96 |
| Limitations | 1% | 79 |
| Conclusion | 2% | 94 |

The real abstract has a median of 196 words, and the median body length is 6,165 words.

Pages become words at `words_per_page` (default 750). This number is an assumption, not a measurement, because the real texts carry no page count. You can change it in `defaults`.

## How the plan uses it

The planted facts stay exactly as at natural length: same facts, levels, paragraphs and markers. Nothing else is planned.

- **Section budgets:** each section of the paper gets its real share of pages x words_per_page.
  - Shares of sections the paper lacks are spread over the ones it has.
  - The ablation takes a quarter of the results budget.
  - A table row counts as 12 words.
- **Free paragraphs:** paragraphs without facts are added until each section reaches its budget, spread between the paragraphs with facts. Each one is about the section's real median paragraph length.
- **Word targets:** every paragraph gets a word target (`words` in the plan). A paragraph with facts gets at least 24 words per fact plus 20.
- **How the writer fills them:** the writer writes the free paragraphs freely: motivation, how the approach works, discussion. It may name the paper's own entities (`style.names`). It must not give numbers, results, comparisons or findings.
- **Study context:** free paragraphs in the method and the experimental setup also get the paper's studies as context (`style.study`): their kind, workload and hardware, from the study facts. This is context, not a planted fact. The writer must not describe a different kind of study, for example a simulator when the study is a lab experiment.
- **Checking:** the blind reader still lists every unplanned statement (additions). There is no target on them; the report counts them.

For the caching demo at 6 pages:

- **Length:** a paper has about 4,700 planned words, so about 6 pages.
- **Facts:** about 5% of the words are inside planted facts. The rest is free prose, most of it in the method section (about 2,400 words).
- **Papers without a study (P7, P9):** their budget goes to the introduction and related work.

## Writing some papers again

`paperbuilder build <input> --out <run> --papers P3` writes only P3 again. The other papers are kept as the earlier build left them, and their plans must not have changed. Every paper is then checked again; unchanged model calls come from the cache.
