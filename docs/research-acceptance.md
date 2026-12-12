# Autonomous research acceptance

## December 12, 2026 decision

**NO-GO for unattended research.** Live workers demonstrated concurrency and produced independently verified algorithms. Live literature search succeeded. The discovery trials stopped before independent prior-art reviews or a cited opportunity report could be published. Both native CLIs reported authenticated first-party sessions. Their zero-cost inference entitlement was unverified, so the acceptance runs used labeled scripted orchestration.

| Readiness item | Status | Evidence |
| --- | --- | --- |
| Remote model connectivity | PARTIAL | Eleven live calls in coding run `b970863b9860447f`, including nine attributed completions from AI Horde and Kilo Gateway. Kilo also handled discovery requests. Pollinations reached the rolling daily limit and OVHcloud was in cooldown after HTTP 429. |
| Available models and providers | PARTIAL | The keyless pool initially reported 15 distinct benchmarked models available across AI Horde and Kilo, with two available worker slots. This was a point-in-time pool measurement. AI Horde's readiness applies to its fixed public workflows. Discovery initially admitted two exact Kilo model IDs, sharing one Kilo slot. |
| Actual maximum demonstrated concurrency | PASS | The coding run logged two overlapping attributed completions. Discovery demonstrated one, due to its single eligible provider. |
| Claude Code supervisor | PARTIAL | First-party CLI login passed. No inference was authorized without a confirmed spend-free entitlement. |
| Codex supervisor | PARTIAL | ChatGPT CLI login passed. No inference was authorized without a confirmed spend-free entitlement. |
| Research discovery | PARTIAL | Six real searches across arXiv and Crossref retrieved 28 distinct records, including ten proceedings records. Two live runs stopped after proposal failures. Nemotron 3.5 Lightning exhausted both tested completion budgets, and Flint timed out. Local end-to-end tests accepted source-grounded work from independent worker assignments and rejected a fabricated identifier. |
| Scientific verification | PASS | Fresh and previously saved live candidates across two providers were independently rechecked together in `algorithm-evidence-fc89b51538b4df3d`. Five accepted artifacts passed 5,745 checks. Three other candidates were rejected. The previous publication `e50494ff0d394524` replayed offline. The adversarial suite marked zero flawed units verified and gave every unit its expected disposition. |
| Failure recovery | PASS | An acceptance subprocess was killed after one task committed an output and another was running. Resume reused the completed artifact, marked the in-flight attempt interrupted, retried in a fresh workspace, and passed offline replay. The local gateway integration exercised HTTP 429, cross-route fallback, and dependency isolation. The process-kill test used the bundled mock workload. |
| Dashboard | PASS | Chrome exercised the dashboard and inspected actual experiment state and the literature snapshot. Seventy-two concurrent status and snapshot reads succeeded. Thread sampling identified the old credential-bearing process stuck in SQLite WAL open/close operations. The updated server retains a connection for the dashboard lifetime. This preserves the WAL across request threads. |
| Overall autonomous research | FAIL | No live end-to-end discovery publication or native supervisor execution under the zero-cost constraint. |

The previous credential-bearing dashboard returned HTTP 200 for its static shell and timed out on database-backed endpoints. Credentials stayed inside the original process. The updated dashboard did not inherit those process-memory keys, so the acceptance did not revalidate account-based routes. No key was read or exported. Live requests used exact free worker routes with no paid fallback. The remote-only policy tests passed, and the project tree contained no model weights.

## Run and inspect

Start the dashboard with `python3 -m research_swarm serve`. Under **Model pool**, let provider checks finish and select **Run research discovery acceptance**. The workflow runs the fixed objective “Discover promising, underexplored research problems in LLM inference efficiency.” It searches the two tracks independently using the public scholarly APIs. [arXiv API](https://info.arxiv.org/help/api/user-manual.html) · [Crossref REST API](https://www.crossref.org/documentation/retrieve-metadata/rest-api/)

Two independent model groups work on speculative decoding and KV cache policies. The groups swap roles for the prior-art reviews. Each reviewer must cite a newly retrieved work and record overlap, uncertainty, feasibility, and potential impact. The report ranks the reviews by equal-weight scores. Verification resolves identifiers against the hash-pinned corpus and refuses publication when required citations are missing or fabricated. The review scores and descriptions of novelty remain provisional. The corpus contains bibliographic metadata and short abstract excerpts where available. Full-text review, exhaustive search, and experimental confirmation remain outside this acceptance run.

Open **Artifacts → Open retrieved literature snapshot** to inspect the search queries, source metadata, and response hashes, including on failed runs. A completed run also displays **Open cited opportunity report**. The CLI runs the same workflow against available keyless document routes.

```sh
python3 -m research_swarm discovery-trial
python3 -m research_swarm discovery-report RUN_ID > research-opportunities.md
python3 -m research_swarm replay RUN_ID
```

Replay rechecks the saved citations and files offline. It does not run the scholarly queries or model generation again. The state directory contains exact run IDs and attempts. See the [recorded acceptance metrics](verification-results/acceptance.json) for the runs performed here.
