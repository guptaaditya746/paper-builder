# Span verifier (verify step 7a)

`src/paperbuilder/verifyspans.py` decides, for every fact span and claim span of a checked paper (docs/paper.md),
whether the span really states its fact. Its output is one verdicts file per paper (docs/verdicts.md,
`verdicts.schema.json`).

```python
out = verifyspans.verify(paper, world, plan, caller, notes)   # one verdicts file
verifyspans.verify_files(paper_paths, world_path, plans_path, out_dir, caller)   # paper-X.json -> verdicts-X.json
verifyspans.rates([out, ...], plans)                          # fact recall, claim rate, reasons
verifyspans.export_labels(verdict_files, papers, "labels.csv", world=world, plans=plans)
verifyspans.agreement("labels.csv")                           # after a person fills the label column
```

## Three steps per span

1. **Gates** (`gates(span, paper, world, plan)`, code only). Each gate reads the span text against the world.
   - Names are matched whole-word, by name or alias, case-exact except the first letter. A name two entities share
     is never matched.
   - Numbers are read with `text.numbers_in`. Names that hold digits ("16-core server"), citation brackets ("[2]")
     and table references ("Table 1") are blanked first.
2. **Verifier model**, only when every gate passed. Role `verifier`, prompt `prompts/verify_span_v1.md` (rendered by
   `render(item)`), output `$defs/model_answer`. Its input fields are built by code (`model_input`):
   - `kind`, `part` ("whole", "part 1 of 2", "part 2 of 2");
   - `fact`: `subject`, `measure`, `setting`, `value` in plain words, from the world (value with unit, spread and
     runs at their printed precision; a claim's direction; a citation's stance);
   - `span`, `paragraph` (for a table row: the caption, the header and the row), `other_part` (the other half of a
     distributed fact).
3. **Verdict** (`decide`):
   - `failed`: a gate failed (the model is not asked, `model` is null), or the model says "no" to subject,
     measure or value;
   - `verified`: every gate passed, all three answers are "yes", and the evidence is found inside the span (same
     normalization of quotes, dashes and spaces; case-blind);
   - `unclear`: anything else: an "unclear" answer, no evidence, evidence that is not in the span (for example
     words from the paragraph only), or no valid model answer.

   `attempt` is the paragraph's attempt. `notes` holds the `notes` argument plus the caller's settings notes, so
   "verifier is the same model as writer" (config.SAME_MODEL_NOTE) is always copied.

## Which gates apply

| Fact kind, part | subject_named | measure_named | setting_fits | numbers_match | direction_fits |
|---|---|---|---|---|---|
| result, whole or table row | subject (+ the left-out component of an ablation) | yes | yes | value must be there | - |
| result, part 1 | yes | - | yes | yes (no number expected) | - |
| result, part 2 | - (refers back) | yes | yes | value must be there | - |
| comparison | both compared entities (not in part 2) | yes (not in part 1) | yes | change (size) must be there (not in part 1) | - |
| setup | the entity (not in part 2) | - | - | numeric values only; a fraction may be a percent | - |
| citation | the cited paper's reference number "[n]" | - | - | yes (no number expected) | - |
| claim (plan claim or world author_claim) | compare: the subject; best: the item | yes | - | the claim's study counts and pooled change | yes |

- `measure_named`: the measure's name or alias is in the span, and no other measure is. A unit alone ("846
  req/s") does not name the measure, as in the documented example (R2 of P1). For a table row, the caption and
  header count as well.
- `setting_fits`: no workload or condition (the non-subject kinds of the fact's `about`) is named other than the
  fact's own. The span need not name its own setting.
- `numbers_match`: every number in the span is one of the fact's numbers at its printed precision. A result's
  numbers are value, spread and the study's runs. Precision: the result's `decimals` when given, else the number's
  own decimals. "26.90" passes for 26.9, but "27" does not. Signs are ignored, because changes are printed as sizes.
  Where the span must carry the number (not part 1), the main value must be there too.
- `direction_fits` (claims only):
  - compare: the direction words of the span are read for the measure's better side ("lower" is improves for
    lower-is-better). Study-count phrases ("3 improve, 1 show no effect") are left out. A negation up to three words
    before a word makes it no_effect ("does not reduce"). The gate passes only when every word found reads as the
    planned direction.
  - best: a best-side word ("highest", "best", "beats") and no opposite word ("lowest", "worst").
- Left out on purpose:
  - `measure_named` for setup facts: the property is a field name, not an entity with aliases.
  - `setting_fits` for claims: claims sum up across settings.
  - Every name gate for a distributed part 2, which refers back without the name. The model then checks the
    description against `other_part`.

## Rates

`rates(verdict_files, plans=None)` gives three things:

- **Fact recall** = verified facts / planned facts, with an exact (Clopper-Pearson) 95% interval
  (`stats.clopper_pearson`). A distributed fact counts once, and only as verified when both parts are. Its status is:
  - failed, if any part failed;
  - unclear, if no part failed but not all are verified;
  - missing, if it has no span.

  Without `plans`, the planned facts are the fact spans in the files. With `plans`, every placement counts, so the
  facts of a failed paper (no spans) count as missing.
- **Claims**, the same way, one unit per claim span (claim id and paragraph).
- Span counts per verdict and the top reasons for failed and unclear. A reason key is a failed gate, a model
  answer ("model: measure no"), "evidence not in span" or "no model answer". Every file's notes are kept.

## Hand labels

`export_labels(...)` writes a CSV with one row per verdict and these columns:

- id, paper, kind, fact, part;
- `fact_in_words`, `span`, `context`;
- `verdict` (the model verdict);
- an empty `label` column, to fill with yes or no;
- `notes`.

`blind=True` leaves the verdict column empty and writes the verdicts to `<name>.key.json`. The labeler then cannot
be anchored by them.

`agreement(path)` reads the labels back. It treats verified as yes and failed as no. It gives:

- percent agreement with its exact 95% interval;
- Cohen's kappa;
- the 2x2 counts.

Unclear verdicts are not scored; it counts the labels people gave them. Unlabeled rows are counted too.

## Provenance

The number gate and the three-field verifier follow paperfactory/numspans.py in the thesis repo. The kappa comes
from paperfactory/labels.py. See the module docstring.


## Changes after the first real build (27 Nov 2026)

- **Citations have their own check, by code.** `cites_paper`: the span holds the cited paper's reference number. `stance_fits`: the span's agree or disagree words match the world's stance. A neutral citation has neither kind of word, and a negated agree word reads as disagrees. Both passing means verified with no model call. The verifier is asked only when an agrees or disagrees citation has no stance words, and then only its stance answer counts.
- **The parts of a distributed fact are judged together.** Each part keeps its own gates. A binding gate that fails in any part fails the fact. One model call sees all parts at once, and both parts get the same verdict.
- **Name gates follow the planned level.** On explicit facts, table rows and claims, `subject_named` and `measure_named` bind: a missing name fails the span. On other levels (paraphrased, distributed, complex, contradictory) they are advisory (`binding: false`), and the verifier decides. Naming a different measure always binds.
- **Numbers inside names count for their own fact.** In "the 24-core VM has 24 cores", the alias "24 cores" holds the setup value 24.

## Context fields (setting, year, study kind)

- **`setting_fits`** reports each context field of the fact separately, for example "workload: names Grozos trace;
  condition: 24-core VM not named".
  - Naming another entity of a setting kind always fails.
  - A setting that is not named fails only for an explicit study fact. Elsewhere the paragraph may give it.
- **`year_fits`**: any year in the span (1900 to 2099, not inside a name) must be the study's year. A study fact must
  state its year. `numbers_match` leaves years to this gate.
- **`kind_fits`** (study facts only): the span names the planned study kind and no other.
