# Realism check: do our papers read like real CS papers?

We count simple things in the text of our synthetic papers and in real computer-science papers, and compare the
two. No model reads anything; it is plain counting.

## What we count (per body paragraph)

| measure | what it means |
|---|---|
| `sent_len` | average words per sentence |
| `hedges` | careful words ("may", "suggests", "likely", ...) per 100 words |
| `cites` | citations ("[12]", "[CLRS09]", "(Smith et al., 2019)", ...) per 100 words |
| `numbers` | numbers per 100 words (after names, citations and cross-references are taken out) |
| `para_words` | words in the paragraph |

Only body paragraphs count: no title, abstract, headings, lists, tables, captions, references, appendices or
acknowledgements. At most 40 paragraphs per paper, spread evenly, so long papers do not outweigh short ones.

Before counting, each sentence is cleaned the same way on both sides:

- citations become `[CIT]`;
- cross-references and links ("Figure 3", "Sec. 4.2", "Theorem 5", "line 7", "RQ2", "https://...") become `[REF]`,
  so a pointer like "Table 2" is not counted as a number;
- names (capitalised word runs, acronyms, things like "GPT-4") become `[NAME]`;
- numbers become `[NUM]`. Each placeholder counts as one word.

## The real sample

250 papers from arXiv, 50 per subfield:

| subfield | arXiv categories (main category of the paper) |
|---|---|
| systems | cs.OS, cs.DC, cs.PF |
| algorithms | cs.DS |
| security | cs.CR |
| software_engineering | cs.SE |
| hci | cs.HC |

How they are chosen (`python -m paperbuilder.realsample candidates`):

1. Read the metadata of papers changed on arXiv between June and October 2026 from arXiv's metadata service
   (OAI-PMH), and keep those first sent in 2026 (arXiv id 2601 or later) whose main category is in the subfield.
2. Keep only papers whose licence is **CC BY, CC BY-SA or CC0**. Everything else (arXiv's default licence, any
   "NC" or "ND" licence, missing licence) is left out *before* anything is downloaded.
3. Drop surveys, reviews, SoK papers, theses and the like (by title and comments).
4. For systems, security, software engineering and HCI, put papers whose abstract mentions experiments,
   evaluation, users or measurements first; then newest first.
5. Take 50 per subfield plus 25 spares. The list with each paper's licence is `runs/realism/candidates.json`,
   with a summary in `runs/realism/licence-summary.md`.

How the text is fetched (`... realsample download`): from arXiv's HTML version of each paper
(`arxiv.org/html/<id>`), which arXiv makes from the LaTeX source. We use it instead of the PDF because PDF text
has page headers, footers, broken lines and split words. One request every 3.5 seconds, with a plain program name as
the User-Agent. A paper with no HTML version, or with fewer than 1,500 body words, is skipped and a spare is used.

How HTML becomes text (`realsample.html_to_markdown`): we keep the title, section headings, abstract, paragraphs
and list items. We throw away the reference list, appendices, footnotes, figures, tables and their captions,
algorithm boxes, code listings, author names and the page frame. A formula inside a sentence becomes `[MATH]`
(one word; a formula that is only a number stays a number). Run-in titles like "**Setup.**" are dropped.

The raw texts stay in `runs/realism/` (not in git). In git are only:

- `data/realism/manifest-cs.json`: each paper's id, subfield, licence, title, link and a fingerprint (sha256) of
  its text, so anyone can download and check the same texts;
- `data/realism/stats-cs.json`: the five measures of every real paragraph (numbers only, no text).

`... realsample measure` rebuilds both files from the downloaded texts.

## Comparing a build

```
paperbuilder realism --sample data/realism/manifest-cs.json --papers runs/<build>/papers
```

It measures every `*.md` paper in the folder, compares it with each subfield, and writes
`runs/<build>/realism/realism-cs.md` and `.json` (use `--out` for another folder). One table per subfield:

- **KS D** (read this first): how far apart the two distributions are, from 0 (same) to 1 (no overlap).
- **Cliff's delta**: from -1 to +1; above 0 means our papers have higher values than real ones.
- real and synthetic **median [IQR]** (the middle value and the middle half of values).
- **KS p** and **p (Holm)**: the Kolmogorov-Smirnov test, and the same corrected for testing five measures.

Careful: paragraphs from one paper are alike, but the test treats them as independent, so p-values look
smaller than they should. Trust the effect sizes more than the p-values.

## Limits

- Names are found by simple rules (capital letters), not by a list. It misses some names and catches some
  ordinary words; this happens the same way on both sides.
- The HTML version exists only for papers whose LaTeX arXiv could convert; very unusual papers may be missing.
- Licences are read from arXiv's metadata for the newest version of each paper.
- A section called "Summary" is skipped like an abstract (the old rule from the review-paper check), so a paper
  that ends with "Summary" instead of "Conclusion" loses that section.
- Citation styles counted: numbers ("[12]", "[3-5]", "[12, Thm. 3]"), short keys ("[CLRS09]"), author and year in
  round or square brackets ("(Smith et al., 2019)", "[Bodwin et al., SODA 2018]"), "Smith et al. (2019)".

## The first run (27 Nov 2026)

250 papers kept (50 per subfield, all CC BY, CC BY-SA or CC0); 11 candidates were skipped (8 had no HTML version,
3 were too short). Compared with `runs/caching-demo-v2/papers` (10 papers, 68 paragraphs), the synthetic papers
have shorter paragraphs and sentences and many more citations per paragraph than real papers in every subfield.
