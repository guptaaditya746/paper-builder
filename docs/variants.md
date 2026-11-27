# Variants: change one result, see what changes

A variant is a copy of a finished build where one result has a new value. The pair (base, variant) is a test:
the papers differ in one number, so a question's answer should change in a way we know in advance.

```
paperbuilder variant examples/caching-demo.yaml --change R1=53.0 \
    --base runs/caching-demo --out runs/caching-demo-variant-R1 [--config config.yaml]
```

Code: `src/paperbuilder/variants.py`. Output: a full build folder plus `variant.json`
(schema `src/paperbuilder/formats/variant.schema.json`, check with `formats.validate(v, "variant")`).

## What happens

1. **Change.** Only a result fact's value can change. Any other fact kind, a value that is not a positive number,
   or the same value is refused with a reason and a fix. The new value prints with the fact's decimals, or more if
   you wrote more. Comparison facts built on the result are recomputed.
2. **Re-solve.** Every question's answer is recomputed from the changed world. `variant.json` lists each question's
   answer before and after (exact numbers) and the new gold at the input's precision (`gold_after`). The new gold
   replaces the question's answer in the variant's `world.json`.
3. **Claims.** Author claims are recomputed from the changed world: a truthful claim takes its paper's new
   direction or best item; a summary takes the new study counts and pooled change; an overclaim that gives numbers
   keeps its gap (claimed = new truth + gap). The variant is **refused** when:
   - an overclaim would become true (the question would lose an overclaiming paper),
   - a claim would have no truthful wording left,
   - the plans would break any plan rule (`plancheck.check`: evidence level, overclaim counts, levels, ...).
4. **Which paragraphs.** For each paper, the writer requests of base and variant are built (`write.requests`) and
   the rendered prompts compared paragraph by paragraph.
   - *Rewritten*: the prompt changed (for example a claim's direction). Only these go to the writer.
   - *Refilled*: same prompt, but a number or table cell it holds changed. Numbers are placeholders in the
     prompt, so the old text is kept and the check step fills in the new number. No writer call.
   - Everything else is copied text.
5. **Check again.** Affected papers (any rewritten or refilled paragraph, a changed plan, or a citation of the
   changed result) go through the check step, the span verifier and the blind reader. Other papers are copied.
   Contradictions are code only, so they are checked again for every paper: a claim in an untouched paper can
   disagree with the new gold. `papers.contradictions_changed` lists the papers whose file changed.
6. **Verify the change.** Every span of the changed fact that carries numbers must be `verified` and print the
   new value. `verification.verified` says yes or no; the command exits 1 on no.

The report (`report.html`) starts with a short note: base, change, answers before and after, paragraphs written
again, and whether the new value was verified. `report.json` has the same under `variant`.

## Limits

- One result value per variant; spreads, runs, setups, studies and citations do not change.
- A citation's stance (agrees / disagrees) is kept even if the cited result now points the other way.
- Verifier and reader run on whole affected papers. Their unchanged spans and paragraphs cost no new calls only
  when the variant uses the same `cache_dir` as the base (the default config does).
- Author-claim facts stored in the world (not in plans) are not recomputed; plancheck refuses if they break.
