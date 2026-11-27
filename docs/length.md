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

## How the budget is filled

Step `fill` runs after the distractors. It adds true background facts to each paper until its fillable sections have enough of them:

- **Results:** rows in the paper's study that no question uses. A paper gets at most 64 rows, shown as tables of up to 8 rows.
- **Discussion:** comparisons of two of the paper's own results, made by code. A paper gets at most 32.
- **Related work:** citations of results from papers of the same or an earlier year, with a neutral stance. A paper gets at most 40.
- **Experimental setup and method:** field values of the entities the paper's results name.

Every new fact goes through the distractor step's guard. Every answer is recomputed after each new fact, and the fact is dropped if any answer would change.

Our world cannot fill the real method share (about half a paper), so that share moves:

| Goes to | Share of the method budget |
|---|---|
| Discussion | 35% |
| Results | 30% |
| Related work | 25% |
| Setup | 10% |

## How the plan uses it

- Every paragraph gets a word target (`words` in the plan).
  - A paragraph with facts: about 24 words per fact plus about 20 connecting words.
  - A table paragraph: 45 words.
  - A paragraph without facts: the section's real median paragraph length.
- Paragraphs hold 2 or 3 facts, set from the real paragraph length of the section.
- The introduction, method and conclusion get free paragraphs (at most 3, 2 and 1) until they reach their share of the budget.
- The writer sees the target as `style.words`, with one extra rule: reach the length with connecting text, never with new facts.

For the caching demo at 6 pages:

- **Length:** a plan has about 3,900 words, counting 12 words per table row. That is about 5.2 pages at 750 words per page.
- **Content:** about 60% of the words are inside planned facts, and paragraphs without facts are under 30%.
- **The gap to 6 pages** is the method section, which has no facts to state beyond entity fields.
- **The earliest paper (P1)** has no related work, because it can cite only papers of its own year or earlier.
