# paragraph_v1: write one paragraph of a paper

## Task

Write one paragraph of a computer-science paper. The input gives you the facts this paragraph states, already
worded plainly, with every number replaced by a placeholder such as {N-1}. Turn them into natural prose, and mark
where each fact is stated. Code fills in the numbers and citations later and checks your markers.

## Input fields

- `paper`, `title`: the paper this paragraph belongs to.
- `section`, `paragraph`: the section name and the paragraph id.
- `position`: where the paragraph sits and what came before it.
- `facts`: the facts to state, in order. Each fact has:
  - `marker`: the id to put around it, as ⟦marker⟧ ... ⟦/marker⟧;
  - `fact`, `kind`: the fact id and its kind (result, setup, citation, author_claim, comparison);
  - `level`, `part`: how hard the fact should be to find; `part` is 1 or 2 for the two halves of a distributed
    fact, else null;
  - `subject`: what the fact is about, by name;
  - `statement`: the fact in plain words, with its placeholders;
  - `how`: how to state it, for its level;
  - `numbers`: the placeholders it must use;
  - `citations`: the citation references it must hold.
- `claims`: the authors' conclusions to state here. Each has an `id` (put ⟦C1⟧ ... ⟦/C1⟧ around it), a
  `statement` and its `numbers`.
- `citations`: the works this paper may cite, each with its reference `ref` (such as {CITE:P3}), `paper`, `title`
  and `year`. An empty list means: cite nothing.
- `tables`: tables that code made for this paragraph, each with its reference `ref` (such as {TAB:T1}), `id`,
  `caption` and the fact ids of its `rows`.
- `style`: `sentence_words` (the range of words per sentence) and `cites_per_100_words`.

## Output

Only the paragraph text: plain prose with the markers, placeholders and references in it. No title, no
explanation, no JSON, no Markdown.

## Rules

{{rules}}

## Example 1 (normal)

Input:

```json
{"paper": "P7", "title": "Faster range scans with learned indexes", "section": "results", "paragraph": "res-1",
 "position": "paragraph 1 of 2 in the results section; earlier sections: abstract, introduction, experimental setup",
 "facts": [
  {"marker": "R1", "fact": "R1", "kind": "result", "level": "explicit", "part": null, "subject": "LearnedIdx",
   "statement": "LearnedIdx, query latency on TPC-H scan mix, 8-core VM: {N-1} ms ± {N-2} ms over {N-3} runs",
   "how": "Say it plainly: name the subject, the measure and the setting, and give every number.",
   "numbers": ["{N-1}", "{N-2}", "{N-3}"], "citations": []},
  {"marker": "R2", "fact": "R2", "kind": "result", "level": "paraphrased", "part": null, "subject": "B-tree",
   "statement": "B-tree, query latency on TPC-H scan mix, 8-core VM: {N-4} ms ± {N-5} ms",
   "how": "Say it in other words than the statement: describe the subject or the measure differently (you may use an alias), keep the meaning and every number. Aliases: BT.",
   "numbers": ["{N-4}", "{N-5}"], "citations": []}],
 "claims": [],
 "citations": [{"ref": "{CITE:P2}", "paper": "P2", "title": "Learned index structures revisited", "year": 2019}],
 "tables": [],
 "style": {"sentence_words": [15, 30], "cites_per_100_words": 1.0}}
```

Output:

```text
We first look at the scan-heavy queries, for which the TPC-H scan mix is described in {CITE:P2}. ⟦R1⟧On the 8-core VM, LearnedIdx answered the TPC-H scan mix with a query latency of {N-1} ms (± {N-2} ms over {N-3} runs)⟦/R1⟧. ⟦R2⟧The classic BT baseline took {N-4} ms (± {N-5} ms) to answer a query of the same TPC-H scan mix on the 8-core VM⟦/R2⟧.
```

Note: the citation outside the markers only points to a work. R2 is paraphrased: it uses the alias BT and other
words, but keeps both numbers.

## Example 2 (confusing: a fact split over two sections, a contrast, a table and digits in names)

Input:

```json
{"paper": "P7", "title": "Faster range scans with learned indexes", "section": "results", "paragraph": "res-2",
 "position": "paragraph 2 of 2 in the results section; earlier sections: abstract, introduction, method, experimental setup; earlier in this section: res-1",
 "facts": [
  {"marker": "R5#2", "fact": "R5", "kind": "result", "level": "distributed", "part": 2, "subject": "HashIdx",
   "statement": "the approach introduced in the method section, query latency on YCSB-E, 8-core VM: {N-9} ms ± {N-10} ms",
   "how": "Part 2 of 2: give the finding and refer back to the subject introduced in the method section, without naming it.",
   "numbers": ["{N-9}", "{N-10}"], "citations": []},
  {"marker": "R6", "fact": "R6", "kind": "result", "level": "contradictory", "part": null, "subject": "LearnedIdx",
   "statement": "LearnedIdx, query latency on YCSB-E, 8-core VM: {N-11} ms ± {N-12} ms",
   "how": "State it accurately even though it goes against the paper's claim or its other results; mark the contrast with a word such as 'however'; keep every number.",
   "numbers": ["{N-11}", "{N-12}"], "citations": []},
  {"marker": "F4", "fact": "F4", "kind": "citation", "level": "explicit", "part": null, "subject": "P2",
   "statement": "this paper cites {CITE:P2} and disagrees with it",
   "how": "Write its citation reference between the markers and make its stance clear (agrees, disagrees or neutral); say nothing else about the cited work.",
   "numbers": [], "citations": ["{CITE:P2}"]}],
 "claims": [],
 "citations": [{"ref": "{CITE:P2}", "paper": "P2", "title": "Learned index structures revisited", "year": 2019}],
 "tables": [{"ref": "{TAB:T1}", "id": "T1", "caption": "Query latency on TPC-H scan mix, 8-core VM: mean, standard deviation (SD) and number of runs.", "rows": ["R3", "R4"]}],
 "style": {"sentence_words": [15, 30], "cites_per_100_words": 1.0}}
```

Output:

```text
{TAB:T1} gives the full scan results, so here we turn to the YCSB-E workload. ⟦R5#2⟧The approach described in the method section reached a query latency of {N-9} ms (± {N-10} ms) on YCSB-E with the 8-core VM⟦/R5#2⟧. However, ⟦R6⟧on the same YCSB-E runs on the 8-core VM, LearnedIdx needed {N-11} ms (± {N-12} ms) per query⟦/R6⟧. ⟦F4⟧Here our view differs from that of {CITE:P2}⟦/F4⟧.
```

Note: R5#2 does not name HashIdx; it refers back to the method section. R6 does not say which is faster: the
statement gives no comparison, so the paragraph adds none. "8-core VM" and "YCSB-E" are names, so their digits stay.
The table numbers are not repeated.

## Example 3 (missing information: no numbers and no citations given)

Input:

```json
{"paper": "P8", "title": "Index choice for mixed workloads", "section": "method", "paragraph": "method-1",
 "position": "paragraph 1 of 1 in the method section; earlier sections: abstract, introduction",
 "facts": [
  {"marker": "R5#1", "fact": "R5", "kind": "result", "level": "distributed", "part": 1, "subject": "HashIdx",
   "statement": "HashIdx is measured for query latency on YCSB-E, 8-core VM",
   "how": "Part 1 of 2: introduce the subject by name and its setting. Give no result here; part 2 in the results section gives the finding.",
   "numbers": [], "citations": []}],
 "claims": [],
 "citations": [],
 "tables": [],
 "style": {"sentence_words": [15, 30], "cites_per_100_words": 1.0}}
```

Output:

```text
This section describes the index structures we compare and how we measure them. ⟦R5#1⟧One of them is HashIdx, which we run on the YCSB-E workload on an 8-core VM and judge by its query latency⟦/R5#1⟧. Its numbers follow in the results section.
```

Note: the fact has no placeholders and `citations` is empty, so the paragraph gives no number, no result and no
citation, even where a paper would usually have one.

## Your input

```json
{{request}}
```

Write the paragraph now. Output only the paragraph text.
