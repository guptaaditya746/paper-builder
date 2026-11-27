# paper-builder at a glance

You write questions and their answers. paper-builder invents a small world of computer-science research (approaches, workloads, measures, studies, papers), writes papers in which exactly the evidence for your answers exists, knows where every planted claim sits, and reports how well it worked.

## The pipeline

```mermaid
flowchart LR
    IN[/"input.yaml<br/>schema · entities · questions + answers"/]:::user

    subgraph CODE1["Code only (no model)"]
        direction TB
        LINT["lint<br/>names, fields, answer shapes,<br/>impossible answers"]
        SOLVE["solve<br/>answer → the results<br/>that make it true"]
        WORLD["world<br/>names, papers, years,<br/>citation graph"]
        DIST["distractors + background<br/>true near-miss facts,<br/>facts no question uses"]
        SETUP["study setups + titles<br/>workload, hardware, study kind"]
        PLAN["plan (one per paper)<br/>which fact goes in which<br/>section, paragraph, level;<br/>word budget per section"]
        LINT --> SOLVE --> WORLD --> DIST --> SETUP --> PLAN
    end

    subgraph WRITE["Write"]
        direction TB
        W["writer model<br/>one call per paragraph<br/>facts inside ⟦F12⟧…⟦/F12⟧,<br/>numbers as {N-17}, citations {CITE:P3}"]:::model
        CHK["check (code)<br/>every marker once, no unknown ids,<br/>numbers fit, no refusals<br/>→ fill numbers, strip markers,<br/>record exact positions"]
        REP["one repair call<br/>for a failed paragraph"]:::model
        W --> CHK
        CHK -- fails --> REP --> CHK
    end

    subgraph VERIFY["Verify"]
        direction TB
        SV["span verifier<br/>does each marked span state<br/>its fact? (code gates first)"]:::model
        RD["blind reader<br/>reads each paragraph without the facts<br/>→ unplanned statements (additions)"]:::model
        CON["contradiction check (code)<br/>reader claims vs the world:<br/>values, directions, categories"]
        SV --> RD --> CON
    end

    OUT[/"runs/(dataset)/<br/>papers · world · facts with positions ·<br/>questions + gold · plans · report.html"/]:::user

    IN --> CODE1
    PLAN --> WRITE
    CHK -- passes --> VERIFY
    CON --> OUT

    OUT -.-> VAR["variant<br/>change one result,<br/>rewrite only its paragraphs"]
    OUT -.-> EXP["export<br/>e.g. thesis benchmark format"]
    OUT -.-> REAL["realism<br/>compare with 250 real CS papers"]

    classDef user fill:#e8f0fe,stroke:#4a6fa5
    classDef model fill:#fdecea,stroke:#c0504d
```

Blue: what you give and get. Red: model calls. Everything else is code.

## Why it is built this way

- **Question and answer first.** The answer is given, and code works out the evidence that makes it true, then rechecks every answer from the facts it made.
- **We know where claims go.** Code plans the place of every fact (section, paragraph, sentence or table, difficulty level); the writer only chooses the words, inside markers; code records the exact character positions.
- **Numbers and citations never come from a model.** They are placeholders the writer must use; code fills them.
- **The rest of the text is checked, not trusted.** Text between planned facts is free, so a blind reader looks for unplanned statements and a contradiction check compares them with the world.
- **Length from real papers.** With `pages: 6`, each section gets its share of the words, measured on 250 real CS papers. The writer fills it with free prose around the planted facts (docs/length.md).
- **Measured, every build.** report.html gives fact recall, writer precision, contradictions (of how many judged claims), repairs, cost and time, with exact 95% intervals.

## What a paper looks like inside

```mermaid
flowchart LR
    P["one paper"] --> M["marked text<br/>planted facts: known by construction<br/>(position, level, question it serves)"]
    P --> F["free text<br/>introductions, transitions<br/>→ checked by the blind reader"]
```

## Commands

| Command | Does |
|---|---|
| `paperbuilder lint input.yaml` | check the input, explain problems, suggest fixes |
| `paperbuilder solve input.yaml` | make the evidence for every answer (no model) |
| `paperbuilder estimate input.yaml` | calls, tokens, cost and time before paying |
| `paperbuilder build input.yaml` | the whole pipeline into `runs/<dataset>/` (resumes from cache) |
| `paperbuilder variant input.yaml --change R1=53.0 --base runs/<dataset>` | a copy differing in one result |
| `paperbuilder export runs/<dataset> --to thesis-seed --out <dir>` | write a build in another format |
| `paperbuilder realism …` | compare a build's writing with real CS papers |
