# Verdicts: does each span state its fact (verify step 7a)

One file per checked paper, with schema `src/paperbuilder/formats/verdicts.schema.json`. Example: `src/paperbuilder/tests/data/verdicts-caching-demo-P1.json`, for `paper-caching-demo-P1.json`.

Every fact span and claim span of the checked paper gets one verdict, in three steps.

1. **Gates (code, no model).** Each gate checks the span text against the world:
   - `subject_named`: the fact's subject entity is named, by name or alias;
   - `measure_named`: the measure is named;
   - `setting_fits`: no other workload or condition is named than the fact's own;
   - `numbers_match`: every number in the span is one of the fact's numbers, at its printed precision;
   - `direction_fits`: for claims, the wording's direction matches the plan's statement.

   A gate that does not apply to a fact kind is left out. If any gate fails, the model is not asked: `model` is null and the verdict is `failed`.
2. **Verifier model** (role `verifier`, which must not be the writer's model unless `allow_same_model: true`). It gets the span, its paragraph, and the fact in plain words. It answers `model_answer`: `subject`, `measure` and `value`, each yes, no or unclear, plus `evidence`, verbatim words from the span. For a claim, `value` asks whether the span gives the claim's direction, and its numbers if it has any.
3. **Verdict.**
   - `verified`: every gate passed, all three answers are yes, and the evidence is found inside the span.
   - `failed`: a gate failed, or an answer is no.
   - `unclear`: anything else.

   `reasons` says why, in plain words. `attempt` is 2 after the paragraph's one repair.

`notes` carries settings notes that qualify every verdict, e.g. "verifier is the same model as writer".
