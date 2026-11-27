# When Does AdaptiveCache Help? A Measurement Study of Cache Replacement

## Abstract

Cache replacement policies decide which data a system keeps in fast memory, and their behavior shapes performance across many applications. Designers often adopt adaptive policies on the strength of benchmark results, yet the conditions under which such policies actually pay off are rarely examined systematically. This paper addresses that gap by studying when adaptivity helps and when it does not, offering guidance for practitioners who choose a replacement strategy.

## Introduction

This paper examines when adaptive cache replacement policies deliver measurable benefits over simpler alternatives, a question that matters for anyone choosing a caching strategy for a real system. Replacement policies are often evaluated on narrow workloads, which can leave practitioners unsure whether the added complexity of an adaptive design is justified in their own settings. Understanding the conditions under which such policies help is therefore useful both for system designers and for researchers who build on this body of work. This section sets out the motivation for a closer look at that question.

## Method

This section describes the method behind our measurement study and explains why its design matters for the conclusions we draw. A careful method section lets readers judge whether the observed behavior comes from the cache policy itself or from the choice of workloads, traces and hardware. Because cache replacement results are often sensitive to such details, we describe the setup in enough depth for others to repeat the measurements and check them.

## Experimental Setup

This section describes the experimental setup we use to evaluate AdaptiveCache, including the trace, the machine and the metric. ⟦R1#1⟧We measure AdaptiveCache on the Grozos trace and judge it by its p99 latency on a 24-core VM⟦/R1#1⟧. ⟦F3⟧The 24-core VM provides 24 cores for each run⟦/F3⟧, and the remaining details of the environment follow below.

Next, we describe the simulation study reported in this paper. ⟦F62⟧The study ran on the Grozos trace and a 24-core VM, and it is a simulation rather than a run on a real system. In total, the study used 10 runs for each setting and was carried out in 2015.⟦/F62⟧ The remaining setup details follow below.

The final setup detail concerns how far the evidence reaches. ⟦F56⟧One study in this paper replays the Grozos trace on a 24-core VM, run as a controlled lab experiment on a test system. Each setting was repeated 5 times across the study, which was carried out in 2015⟦/F56⟧.

## Results

We now turn to the measurements on the Grozos trace, using tail latency as the measure. ⟦R1#2⟧The approach introduced in the experimental setup section reached a p99 latency of 26.9 ms (± 2.2 ms) on this trace on the 24-core VM⟦/R1#2⟧. ⟦R2⟧On the Grozos trace with the 24-core VM, LRU had a p99 latency of 53.7 ms (± 3.2 ms)⟦/R2⟧.

⟦F51⟧On the 24-core VM, AdaptiveCache reached a hit ratio of 10.1% (± 0.8%) on the Grozos trace⟦/F51⟧.

## Limitations

Cache replacement policies are judged by the conditions under which they are measured, and any reader who wishes to apply such results must first know where those conditions end. The boundaries of a measurement study shape how its observations should be read, since a policy that performs well under one workload mix may not hold under another. Stating these boundaries plainly lets readers judge how far the earlier findings extend and where they should be treated with caution. The remaining discussion marks the areas in which further evidence would be needed before broader conclusions are drawn.

## Conclusion

This study asked when AdaptiveCache helps, and we close by summarizing what our measurements show. ⟦C1⟧AdaptiveCache gives lower p99 latency than LRU⟦/C1⟧. The limitations discussed above bound how far this result should be carried over to other workloads and deployments, so readers should weigh it against the settings we tested. We hope the measurement approach used here helps others check cache replacement policies under their own conditions.
