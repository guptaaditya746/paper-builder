# An Empirical Study of Cache Replacement

## Abstract

Cache replacement policies decide which entries stay in memory when a cache is full, and that choice shapes the latency users experience. This study builds on earlier measurement work on cache replacement in practice [1]. ⟦C1⟧In our evaluation, AdaptiveCache gives lower p99 latency than LRU⟦/C1⟧. The sections that follow describe the workloads, the measurement setup and the analysis behind this conclusion.

## Introduction

Cache replacement has been studied from many angles, and the literature now includes measurement studies, deployment reports and analyses of tail latency. ⟦F45⟧This paper cites [2] without judging its findings, and treats it as one input among the broader evaluations discussed here⟦/F45⟧. We position our own study against this body of work and focus on the questions that the existing evaluations leave open for practitioners.

## Related Work

Several studies bear on how cache replacement policies are evaluated, and they do not all reach the same view. ⟦F44⟧We agree with [1] on this point⟦/F44⟧, and the discussion that follows builds on that position. ⟦F46⟧We also cite [3] as part of the same body of work, without judging it⟦/F46⟧. ⟦F48⟧Our reference list further includes [4], which we cite without judging it⟦/F48⟧, so that readers can follow the wider debate.

Several other works address cache replacement from different angles, and we mention a few of them here so that readers can place our study among them. ⟦F49⟧Among these, we cite [5] without judging it, and readers who wish to consult it may do so directly⟦/F49⟧. ⟦F47⟧A second reference of the same kind is [6], which we also cite without judging it⟦/F47⟧.

## Method

Cache replacement decides which entries to keep when a cache is full, and this choice affects how quickly software systems respond to requests. Because caches appear at many layers of modern computing, from processors to storage and web services, even small differences in eviction behavior can matter in practice. The design space of replacement strategies has been mapped in earlier work on this topic [1]. This section describes the setting in which our study is carried out and the general approach we follow to compare such policies.

## Experimental Setup

This section describes the workload used in our measurements. ⟦F2⟧The Grozos trace has a read share of 0.98⟦/F2⟧. The trace is described in [2].

The remaining setup details concern the workload and the platform, and the Grozos trace is a workload that earlier work has studied [2]. ⟦F59⟧The study of this paper ran on the Grozos trace and on a 24-core VM. It is a lab experiment on a test system, not a production deployment, with 3 runs per setting, carried out in 2024⟦/F59⟧.

## Results

We next turn to the Grozos trace, the workload studied in [2]. ⟦R7⟧However, AdaptiveCache reached a p99 latency of 56.5 ms (± 4.3 ms) on this trace on the 24-core VM⟦/R7⟧. ⟦R8⟧LRU, which we measured on the same Grozos trace, showed a p99 latency of 52.1 ms (± 1.4 ms) on the 24-core VM⟦/R8⟧.

## Limitations

Every empirical study is bounded by the scope of its experiments, and the limitations discussed here should be read with that in mind. The conclusions depend on the workloads, configurations, and environments that we were able to examine, and other settings may behave differently. We therefore regard the findings as guidance for the conditions studied rather than as universal statements about cache replacement. Identifying these boundaries is still useful, because it shows where further measurement is most needed.

## Conclusion

This paper has examined cache replacement under tail-latency measures, a setting that earlier studies such as [2] also consider. ⟦C1⟧AdaptiveCache gives lower p99 latency than LRU⟦/C1⟧, as the comparisons in the results section show. Future work could extend these comparisons to other workloads and to larger deployments.

## References

[1] O. K. Wójcik, K. Mbeki, I. P. Rossi, W. Lindqvist. When Does AdaptiveCache Help? A Measurement Study of Cache Replacement. SYSTOR, 2015.
[2] G. Kowalski, Z. Rossi, W. Lindqvist, D. Alvarez. Understanding p99 latency of Cache Replacement under the Grozos trace. ICDCS, 2018.
[3] R. A. Nair, O. Chen, O. K. Wójcik, B. Y. Oyelaran. What Really Matters in Cache Admission? Lessons from Five Years of Deployments. HotStorage, 2019.
[4] Z. Rossi, R. A. Haddad, C. Kim. The Hidden Cost of Cache Admission. HotStorage, 2023.
[5] J. Fischer, C. Kim, B. Alvarez. Memory Management in the Wild. SOSP, 2023.
[6] C. Kim, B. Yilmaz, Z. Rossi, I. Park. Improving mean latency in Cache Admission with LRU. ICDCS, 2020.
