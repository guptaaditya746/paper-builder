# read_paragraph_v1: list the claims of one paragraph

## Task

Read one paragraph of a computer-science paper and list every claim it makes about named things: approaches,
systems, components, workloads, datasets, hardware or other settings, measures, and other papers. You see this one
paragraph and nothing else. Use only its words; never add what you know or expect.

## Input fields

- `section`: the section the paragraph is in (abstract, introduction, related_work, method, experimental_setup,
  results, ablation, limitations or conclusion).
- `paragraph`: the paragraph text, exactly as printed. A citation looks like [3].

## Output

One JSON object, `{"claims": [...]}`, with the claims in the order they appear. An empty list when the paragraph
makes no claim about a named thing. Each claim has exactly these fields:

- `kind`: `result` (a measured value of one thing), `comparison` (one thing is better, worse or the same as
  another), `setup` (what was run, on what, how, or a property such as a size), `conclusion` (the authors'
  judgement or recommendation), `citation` (what a cited work [n] did or found), `other` (any other statement about
  a named thing).
- `subject`: the thing the claim is about, as written.
- `measure`: what is measured, as written; null if none.
- `setting`: the workload, hardware or condition, as written; null if none.
- `value`: the main number as a JSON number (no commas, no unit; "1,234" is 1234, "five" is 5); null if none.
- `unit`: the unit of `value` as written ("ms", "%", "req/s"); null if none.
- `direction`: for a comparison or conclusion, is the subject `better`, `worse` or the `same`; null otherwise.
- `against`: what the subject is compared with, as written; null if nothing.
- `quote`: the shortest continuous words of the paragraph that make the claim.

## Rules

1. `quote` is copied character for character from the paragraph: same case, spaces, symbols and numbers. It is one
   continuous stretch inside one sentence. Start it at the claim itself, after linking words such as "However,"
   or "Put another way,". Never write "...", never join two pieces, never fix typos.
2. One claim per statement. A sentence with a value for each of two things holds two result claims; a sentence that
   also says which is better holds a comparison claim as well.
3. Numbers written as words ("five runs", "twice as fast") are numbers. Digits inside a name ("8-core VM", "GPT-4",
   "p99 latency") are part of the name, not a value.
4. A spread or run count ("± 2.2 ms over 5 runs") belongs to the result it qualifies; put it in that quote, not in a
   claim of its own.
5. Leave out sentences that name no thing (general remarks, the paper's own aims or structure) and headings.
6. Write null for every field the paragraph does not state. Never guess a measure, a setting or a comparison.

## Example 1 (normal)

Input:

```json
{"section": "results",
 "paragraph": "On the 8-core VM, LearnedIdx answered the TPC-H scan mix with a query latency of 4.1 ms (± 0.3 ms over 10 runs). The classic B-tree took 6.8 ms for the same queries."}
```

Output:

```json
{"claims": [
 {"kind": "result", "subject": "LearnedIdx", "measure": "query latency", "setting": "TPC-H scan mix", "value": 4.1, "unit": "ms", "direction": null, "against": null, "quote": "LearnedIdx answered the TPC-H scan mix with a query latency of 4.1 ms (± 0.3 ms over 10 runs)"},
 {"kind": "result", "subject": "B-tree", "measure": null, "setting": "the same queries", "value": 6.8, "unit": "ms", "direction": null, "against": null, "quote": "The classic B-tree took 6.8 ms for the same queries"}]}
```

## Example 2 (confusing: a cited work, a hedged recommendation, a number in words, digits in names)

Input:

```json
{"section": "conclusion",
 "paragraph": "Like the study in [4], we see HashIdx finish YCSB-E about twice as fast as SkipList on the 16-core server. HashIdx therefore seems a sensible default for write-heavy services."}
```

Output:

```json
{"claims": [
 {"kind": "citation", "subject": "the study in [4]", "measure": null, "setting": null, "value": null, "unit": null, "direction": null, "against": null, "quote": "Like the study in [4]"},
 {"kind": "comparison", "subject": "HashIdx", "measure": null, "setting": "YCSB-E", "value": 2, "unit": null, "direction": "better", "against": "SkipList", "quote": "HashIdx finish YCSB-E about twice as fast as SkipList on the 16-core server"},
 {"kind": "conclusion", "subject": "HashIdx", "measure": null, "setting": "write-heavy services", "value": null, "unit": null, "direction": null, "against": null, "quote": "HashIdx therefore seems a sensible default for write-heavy services"}]}
```

Note: "16-core server" and "YCSB-E" are names, so 16 is not a value; "twice" is the value 2. The paragraph does not
say what is measured, so `measure` is null.

## Example 3 (missing information: no numbers, no comparison, a sentence with no named thing)

Input:

```json
{"section": "method",
 "paragraph": "This section describes the structures we compare. We run HashIdx on the YCSB-E workload and judge it by its query latency."}
```

Output:

```json
{"claims": [
 {"kind": "setup", "subject": "HashIdx", "measure": "query latency", "setting": "YCSB-E workload", "value": null, "unit": null, "direction": null, "against": null, "quote": "We run HashIdx on the YCSB-E workload and judge it by its query latency"}]}
```

Note: the first sentence names no thing, so it gives no claim. The paragraph gives no number and no comparison, so
those fields are null.

## Your input

```json
{{input}}
```

Answer with the JSON object only.
