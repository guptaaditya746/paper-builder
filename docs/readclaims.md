# Reader claims: what a blind reader finds (verify step 7b)

One file per checked paper, with schema `src/paperbuilder/formats/readclaims.schema.json`. Example: `src/paperbuilder/tests/data/readclaims-caching-demo-P1.json`.

**The reader model** (role `reader`) gets one paragraph and nothing else: no facts, no plan. It lists every claim the paragraph makes about named things (`reader_answer`). For each claim it gives:
- `kind`: result, comparison, setup, conclusion, citation or other;
- `subject`, `measure`, `setting`, `value`, `unit`, `direction` (better, worse or same) and `against`, all as written, null when the paragraph does not say;
- `quote`: the shortest verbatim words that make the claim.

**Code then adds:**
- `start` and `end`: where the quote is in the paper text. A quote that is not found verbatim gets null, and the claim is not used.
- `entities`: world entity ids named in the quote, by name or alias.
- `spans`: the planted spans the quote overlaps.
- `addition`: true when the quote names a world entity and is not wholly inside planted spans.

An addition is a statement about the world that the plan did not plant: writer precision = planted / (planted + additions). In the example, "We replay the CDN edge trace on a 16-core server" (setup, no span) and "which makes it a good default for edge caches" (only partly inside claim C1) are additions.

The contradiction check (7c) compares these claims, and the plan's author claims, with the world and with each other across sections.
