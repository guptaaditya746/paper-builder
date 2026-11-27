# Study setup facts and titles (studies.py)

Runs after distractors and background, before the plan.

## Why

The first real build had four false statements that no check saw. All four came from things the world did not plan:

- P8 got its first study in the distractor step, after the world had titled it from question q2's setting ("under the
  read-heavy trace"). Its only result is on the Grozos trace. The writer followed the title in the method and the
  conclusion. Its one fact span was right, so the span verifier passed it.
- P4's title came from a template, "Lessons from Deploying AdaptiveCache in Production". The abstract followed it,
  but the study was never planned as a deployment.

## What it adds

1. **Titles.** A paper's title may name only settings and measures its results use, and only study kinds its studies
   are. A paper without studies gets no study-kind words in its title. A title that breaks this is made again from
   the paper's first result.
2. **One `study` fact per study** (world.schema.json `study_setup`):
   - `setting` holds every workload and condition the study's results use, by kind.
   - `runs` and `year` come from the study.
   - `study_kind` is `lab`, `simulation` or `deployment`. It is drawn per study from `defaults.study_kinds`; the
     default shares are 0.7 / 0.2 / 0.1.

   The plan places the fact in the paper's experimental setup. The writer sees it as a setup fact with placeholders
   for runs and year. After it, the paper's results no longer repeat the runs.

## Who uses it

| Step | What it checks with the study fact |
|---|---|
| Check step | The study span names its planned kind and no other kind. A failure triggers the paragraph's one repair. |
| Span verifier | `setting_fits`: every setting entity is named (binding at the explicit level). `year_fits`: the planned year. `kind_fits`: the planned kind. `numbers_match`: the runs. |
| Contradiction check | `world_setting`: claims about the paper's own work are compared with these values (docs/contradictions.md). |

`kinds_in(text)` finds study-kind words. It skips a kind word that is negated, as in "not a production deployment".
