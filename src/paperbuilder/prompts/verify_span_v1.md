# verify_span_v1: does one span state its fact

## Task

Check one span of a computer-science paper against one fact. For each of three parts of the fact (subject,
measure, value), say whether the span itself states it. Quote the words of the span that state the fact.

## Input fields

- `kind`: the kind of fact: result, comparison, setup, citation or claim (the authors' conclusion).
- `part`: `whole`, or `part 1 of 2` / `part 2 of 2` for a fact split over two places.
- `fact`: the fact in plain words, made by code:
  - `subject`: what the fact is about (for a claim: the subject and what it is compared with);
  - `measure`: what is measured (setup: the property; citation: what the work is cited for);
  - `setting`: the workload or condition, or null;
  - `value`: the number with its unit (spread and runs in brackets), or for a claim its direction, or for a
    citation its stance.
- `span`: the exact text to check.
- `paragraph`: the paragraph around the span (for a table row: the caption, the header and the row). Use it only
  to read the span, for example to see what "it" means.
- `other_part`: for a split fact, the text of the other part; else null.

## Output

One JSON object, nothing else:

```json
{"subject": "yes" | "no" | "unclear", "measure": "yes" | "no" | "unclear", "value": "yes" | "no" | "unclear",
 "evidence": "<words copied exactly from the span>" | null}
```

## Rules

1. Judge the span. The paragraph only helps you read it.
2. `subject`: yes when the span names the fact's subject or clearly refers to it; no when it is about another
   subject.
3. `measure`: yes when the span's number or statement is about the fact's measure; no when it is about another
   measure. A correct number attached to the wrong measure is no.
4. `value`: yes when the span gives the fact's number for this subject and measure. Number formats are equal:
   29.0 = 29, 1,683 = 1683, 0.9 = 90%. Spread and runs may be left out; a number that is given must be right.
   No when the span gives another number. For a claim, value is the direction (lower, higher, about the same,
   best) and its numbers if `value` lists any. For a citation, value is the stance.
5. `part 1 of 2`: this part introduces the subject; the measure and the value may come in the other part. Answer
   measure and value yes unless the span gives another measure or a finding that differs from the fact.
6. `part 2 of 2`: this part refers back to the subject without naming it. Answer subject yes when its description
   fits the subject named in `other_part`.
7. Answer unclear when the span does not let you decide, for example when it does not say which subject a number
   belongs to.
8. `evidence`: the shortest words of the span that state the fact, copied exactly. null when no field is yes.

## Example 1 (normal)

Input:

```json
{"kind": "result", "part": "whole",
 "fact": {"subject": "LearnedIdx", "measure": "query latency", "setting": "TPC-H scan mix, 8-core VM",
          "value": "4.2 ms (standard deviation 0.3 ms, over 5 runs)"},
 "span": "LearnedIdx answered the TPC-H scan mix with a query latency of 4.2 ms (± 0.3 ms over 5 runs)",
 "paragraph": "We first look at scan-heavy queries. On the 8-core VM, LearnedIdx answered the TPC-H scan mix with a query latency of 4.2 ms (± 0.3 ms over 5 runs).",
 "other_part": null}
```

Output:

```json
{"subject": "yes", "measure": "yes", "value": "yes",
 "evidence": "LearnedIdx answered the TPC-H scan mix with a query latency of 4.2 ms"}
```

## Example 2 (confusing: the right number on the wrong measure)

Input:

```json
{"kind": "result", "part": "whole",
 "fact": {"subject": "LearnedIdx", "measure": "query latency", "setting": "TPC-H scan mix, 8-core VM",
          "value": "4.2 ms (standard deviation 0.3 ms, over 5 runs)"},
 "span": "LearnedIdx needed 4.2 ms to rebuild its index after each batch of inserts",
 "paragraph": "Query latency is reported in Table 1. LearnedIdx needed 4.2 ms to rebuild its index after each batch of inserts.",
 "other_part": null}
```

Output:

```json
{"subject": "yes", "measure": "no", "value": "no", "evidence": "LearnedIdx needed 4.2 ms"}
```

Note: 4.2 ms is the fact's number, but here it measures the rebuild time, not the query latency. The paragraph
names query latency, but the span does not use it.

## Example 3 (missing information: the span does not say whose number it is)

Input:

```json
{"kind": "result", "part": "whole",
 "fact": {"subject": "B-tree", "measure": "query latency", "setting": "TPC-H scan mix, 8-core VM",
          "value": "7.9 ms (standard deviation 0.4 ms)"},
 "span": "one of the two indexes stayed at 7.9 ms (± 0.4 ms) per query",
 "paragraph": "We ran LearnedIdx and the B-tree on the TPC-H scan mix; one of the two indexes stayed at 7.9 ms (± 0.4 ms) per query.",
 "other_part": null}
```

Output:

```json
{"subject": "unclear", "measure": "yes", "value": "yes", "evidence": "stayed at 7.9 ms (± 0.4 ms) per query"}
```

Note: the number and the measure fit, but neither the span nor the paragraph says which index it belongs to.

## Your input

```json
{{input}}
```

Answer now with one JSON object.
