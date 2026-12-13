# Research opportunities in LLM inference efficiency

Hypotheses ranked by equally weighted reviewer scores. Ties favor stronger novelty evidence. Scores and interpretations are model judgments. Citation checks establish source identities; the bounded title and abstract search leaves novelty and empirical effects open.

Search date 2026-12-12. 28 retrieved works.

## 1. Bitwidth-Adaptive KV Cache Compression per Transformer Layer

Novelty evidence 1/3 · Feasibility 2/3 · Potential impact 2/3 · Review verdict uncertain

**Hypothesis** Per-layer quantization bitwidth reduces fetch latency without accuracy loss

**Proposed gap (unverified)** No prior work jointly optimizes per-layer KV cache bitwidth under bandwidth constraints

**Experiment** Sweep per-layer bitwidths on LLaMA-2-70B under bandwidth-constrained distributed prefix caching

**Metric** Pareto frontier of network fetch latency versus perplexity degradation

**Falsifier** Uniform 4-bit quantization matches per-layer adaptive on both metrics

**Adversarial review** Paper 1 already frames bandwidth-bottlenecked KV fetches as the compression target in distributed prefix caching, narrowing the gap to 'per-layer adaptive' alone; Paper 3 covers multi-GPU KV management budgets that likely allocate memory per layer, partially overlapping the bitwidth-sweep novelty.

**Remaining uncertainty** Proposal is only distinct if no prior work (incl. Paper 3's multi-GPU allocation, Paper 6's non-prefix repair) has optimized heterogeneous per-layer KV bitwidths within a single bandwidth-constrained fetch schedule on 70B-class models.

### Sources

- [ShadowServe: Interference-Free KV Cache Fetching for Distributed Prefix Caching](https://arxiv.org/abs/2509.16857v1) (2025, preprint)
- [Compute Or Load KV Cache? Why Not Both?](https://arxiv.org/abs/2410.03065v2) (2024, preprint)
- [Mell: Memory-Efficient Large Language Model Serving via Multi-GPU KV Cache Management](https://doi.org/10.1109/infocom55648.2025.11044533) (2025, proceedings-article)
- [SAFE-KV: Causal Suffix Repair for Behavior-Preserving Non-Prefix KV Cache Reuse in RAG](https://doi.org/10.18653/2026.findings-aacl.155) (2026, proceedings-article)

### Numbered review sources

- Paper 1 — [ShadowServe: Interference-Free KV Cache Fetching for Distributed Prefix Caching](https://arxiv.org/abs/2509.16857v1)
- Paper 2 — [Compute Or Load KV Cache? Why Not Both?](https://arxiv.org/abs/2410.03065v2)
- Paper 3 — [Mell: Memory-Efficient Large Language Model Serving via Multi-GPU KV Cache Management](https://doi.org/10.1109/infocom55648.2025.11044533)
- Paper 4 — [ECPrefix: Erasure-Coded Prefix KV Cache for Optimizing Load Balancing in Large Language Model Serving](https://doi.org/10.1145/3770743.3804204)
- Paper 5 — [VisCache: Visual KV Cache Pruning for Efficient Vision Large Language Model Inference](https://doi.org/10.18653/2026.emnlp-main.1196)
- Paper 6 — [SAFE-KV: Causal Suffix Repair for Behavior-Preserving Non-Prefix KV Cache Reuse in RAG](https://doi.org/10.18653/2026.findings-aacl.155)

## 2. Cache-Pressure-Aware Speculation Budgets in Batched Decoding

Novelty evidence 1/3 · Feasibility 2/3 · Potential impact 2/3 · Review verdict uncertain

**Hypothesis** Dynamic speculation depth scaling with KV-cache pressure boosts throughput

**Proposed gap (unverified)** No prior work ties tree depth to live KV-cache eviction signals

**Experiment** Limit AdaTree depth by memory-bandwidth on Llama-2-7B via vLLM

**Metric** tokens/s up or idle-fraction down

**Falsifier** Throughput unchanged or worse versus fixed-depth baseline

**Adversarial review** AdaSpec and ALISE already couple speculation budget to serving pressure (SLO violations, scheduling signals), and Paper 2 shows batching interactions that modulate effective throughput; the proposal's core lever—KV-cache eviction pressure as a depth signal—is narrower and may be subsumed by existing memory-aware admission policies that already throttle draft length when GPU memory saturates.

**Remaining uncertainty** The gap holds only if live eviction-rate (not just occupancy) is a strictly better predictor than the memory-pressure or SLO-laxity signals used in AdaSpec and ALISE; if vLLM's eviction policy is already the bottleneck, depth scaling adds no headroom and the falsifier triggers.

### Sources

- [AdaTree: Serving-Aware Adaptive Tree Construction for Speculative Decoding](https://arxiv.org/abs/2611.38572v1) (2026, preprint)
- [The Synergy of Speculative Decoding and Batching in Serving Large Language Models](https://arxiv.org/abs/2310.18813v1) (2023, preprint)
- [Acceptance-Guided Adaptive Speculative Decoding for Efficient Large Language Model Inference](https://doi.org/10.1109/icassp55912.2026.11463423) (2026, proceedings-article)

### Numbered review sources

- Paper 1 — [AdaTree: Serving-Aware Adaptive Tree Construction for Speculative Decoding](https://arxiv.org/abs/2611.38572v1)
- Paper 2 — [The Synergy of Speculative Decoding and Batching in Serving Large Language Models](https://arxiv.org/abs/2310.18813v1)
- Paper 3 — [Acceptance-Guided Adaptive Speculative Decoding for Efficient Large Language Model Inference](https://doi.org/10.1109/icassp55912.2026.11463423)
- Paper 4 — [Distributed Adaptive Speculative Decoding: Accelerating Large Language Model Inference With Context-Aware Draft Selection](https://doi.org/10.1109/isdfs69419.2026.11459120)
- Paper 5 — [ALISE: Accelerating Large Language Model Serving with Speculative Scheduling](https://doi.org/10.1145/3676536.3676659)
- Paper 6 — [AdaSpec: Adaptive Speculative Decoding for Fast, SLO-Aware Large Language Model Serving](https://doi.org/10.1145/3772052.3772239)

## Search log

- decoding / proposal · https://export.arxiv.org/api/query · all:"speculative decoding" AND (all:"serving" OR all:"batching") · 5 results
- decoding / review · https://export.arxiv.org/api/query · all:"speculative decoding" AND (all:"adaptive" OR all:"load" OR all:"tail latency") · 5 results
- decoding / review · https://api.crossref.org/works · adaptive speculative decoding large language model serving load acceptance · 5 results
- cache / proposal · https://export.arxiv.org/api/query · all:"KV cache" AND (all:"prefix caching" OR all:"disaggregated serving") · 5 results
- cache / review · https://export.arxiv.org/api/query · all:"KV cache" AND (all:"eviction" OR all:"multi-tenant" OR all:"cache transfer") · 5 results
- cache / review · https://api.crossref.org/works · large language model serving KV cache prefix reuse eviction disaggregated inference · 5 results
