# Autonomous research acceptance

## December 12, 2026 verified native publication

**GO for the bounded native-supervised workflow.** Run `bf5adc53df984525` published a correct artifact after two live worker calls, independent CLI decisions, and a rejected revision. Offline replay matched the publication. Unattended production research outside the tested workflow remains unverified.

| Acceptance item | Status | Evidence |
| --- | --- | --- |
| Independent native supervision | PASS | Claude Code requested `claude-sonnet-4-6` and Codex requested `gpt-6.2-sol` through their first-party subscription sessions. Both independently planned. Codex reviewed Claude's selected plan. Both independently reviewed the initial output, the revised output, and the final candidate. |
| Remote generation and fallback | PASS | AI Horde's `Qwen/Qwen3.8-Flash-Next` returned 140. Codex objected to the JSON packaging. The scheduler recorded a switch to the pinned `koboldcpp/Apertus-v1.5-8B`, which returned 70. |
| Deterministic verification | PASS | Exact arithmetic proved the original result and rejected 70. Both supervisors rejected the revised output. All per-round evidence and the rejected terminal receipt were preserved. |
| Verified publication | PASS | After the prompt clarified that the worker replies with an integer and the orchestrator publishes an identity JSON object, both supervisors independently approved the re-verified original. `answer-1.json` was published with right-hand side `140`. The final review used the saved worker output and made no new worker call. |
| Offline replay | PASS | Replay reproduced the artifact hash `fee4aa6df75d06cfd0715634fabe61a72519be08f382b529c6505b6f7bd6ac9b` and receipt hash `39d6ab11a6620cc7d0b770ffb8be4016e9f348c2a059d6846d8115e69b703d08`. |

The one-task run used included native allowances and keyless remote workers. It used no paid inference routes, local models, saved worker API keys, or new literature retrieval. All 116 automated tests passed, including Chrome and OpenHarness integration. A separate browser check displayed the actual publication as live and verified.

```sh
python3 -m research_swarm supervisor-trial --allow-subscription \
  --worker-model Qwen/Qwen3.8-Flash-Next \
  --worker-model koboldcpp/Apertus-v1.5-8B
python3 -m research_swarm replay bf5adc53df984525
```

The archived [acceptance evidence](verification-results/acceptance.json) includes the independently reviewed plans, both worker responses, the rejected result, the live final decisions, and the published artifact.

## December 12, 2026 native supervisor trial

**Initial native-supervision baseline.** Both installed CLIs independently planned and reviewed the same live worker task. This trial verified that the swarm stops a bad result. The free worker never produced a correct artifact to publish in this earlier run.

| Acceptance item | Status | Evidence |
| --- | --- | --- |
| Claude Code | PASS | Claude Code 2.1.72, first-party session, requested `claude-sonnet-4-6`. It independently planned direct enumeration of seven squares, then rejected the worker's answer and requested a correction. |
| Codex | PASS | Codex CLI 0.172.0, ChatGPT session. The legacy `gpt-5.4` pin was rejected. The installed first-party model catalog listed `gpt-6.2-sol` as its default. The run recorded that replacement and reused Claude's checkpoint. Codex proposed a closed-form cross-check, approved Claude's plan, and independently rejected the result. |
| Live worker delegation | PASS | The chosen plan delegated one arithmetic task to the benchmarked AI Horde route `Qwen/Qwen3.8-Flash-Next`. The same route served three attributed calls, including two bounded output-format retries. |
| Scientific gate and replay | PASS | The worker submitted 91 for the sum of squares from one through seven. The exact verifier returned 140 and blocked publication. Both supervisors also returned explicit rejection and revision requests. Offline adjudication reproduced the exact rejection and counterexample. The earlier published discovery run still replays offline. |
| Correct native-approved publication | PARTIAL | No verified result was published by this bounded native trial. The earlier live discovery report remains verified and used scripted supervision. |
| Provider-key restart | PASS | A fresh Keychain-backed dashboard process on port 8772 restored all five replacement keys. The restarted dashboard displayed their sanitized catalog statuses. |
| Account-backed provider connectivity | PARTIAL | Cohere listed four eligible routes. Requesty and Routeway returned catalogs with zero eligible free routes. Groq returned HTTP 403 and Z.ai returned HTTP 401. These were catalog checks only. |

Trial ID `348944db22564cbb`. The account owner explicitly authorized included subscription usage and confirmed that paid credits, overages, and auto-reload could not be charged. The run used first-party CLI sessions and one exact free remote worker. No paid fallback, model downloads, or second research experiment were used.

All 114 automated tests passed, including Chrome and OpenHarness integration. Chrome also confirmed the actual trial's two native agents, included-allowance policy, and unpublished rejection.

```sh
python3 -m research_swarm supervisor-trial --allow-subscription
```

The command is limited to one public math artifact. Both native supervisors have isolated, tool-disabled sessions. A deterministic verifier evaluates the artifact, and both live supervisors review the result. A scientific rejection or supervisor objection prevents publication. The Openference key shared in chat was neither used nor saved. Openference still requires a streaming adapter and a plan or existing credit balance. [Openference free API requirements](https://www.openference.com/free-ai-api)

## December 12, 2026 blocker retest

**NO-GO for unattended research.** The bounded discovery workflow now completes with real free hosted workers and publishes a source-grounded report. Genuine Claude Code and Codex supervision still requires authorization for included subscription usage and confirmation that paid usage cannot start.

| Blocker | Status | Evidence |
| --- | --- | --- |
| Credential persistence | PASS | Native macOS Keychain stored, retrieved across interpreter restarts, updated, and deleted a synthetic record. Dashboard tests confirmed restart restoration, migration from reachable in-process credentials, and absence of the synthetic key from responses and SQLite. |
| Existing account reconnection | PARTIAL | The old dashboard's credential-bearing process still times out on its API. Its in-memory keys were unavailable to migrate through the app. Keychain had no previously saved production entries for this state directory. Account-backed routes remain unverified. |
| Live research discovery | PASS | Run `30a698e3b6104747` retrieved 28 records from six searches, then published two proposals and two independent prior-art reviews. The final outputs came from two distinct AI Horde models. Kilo also returned a completion that exhausted its token budget. Three retries recovered from that failure and two timeouts. Two attributable calls overlapped. |
| Citation verification and replay | PASS | Sixteen source-identifier and bibliographic checks passed. A separate lookup matched all 12 report links to the saved corpus and current registry records, including four arXiv preprints and eight Crossref proceedings records. The four output files replayed offline against their original hashes. Reviewers rated both opportunities uncertain. |
| Native Claude Code and Codex | PARTIAL | Both first-party logins were checked again. Neither CLI launched inference. The included-allowance opt-in refuses API-key supervisors, rechecks each CLI login, and prevents switching an included-allowance run to paid mode on resume. Account-level overage and credit settings are outside the local login check. |
| Scientific verification and failure recovery | PASS | The prior live algorithm publication replayed offline. The adversarial suite recorded zero false acceptances. A separate process kill during the bundled mock workload preserved the completed task, retried the interrupted task, and passed offline replay. |
| Overall autonomous research | FAIL | Native planning, delegation, and review on the two user sessions remain unverified. Account-backed workers remain outside the tested pool. |

[Published opportunity report](verification-results/research-opportunities.md) · [Machine-readable evidence](verification-results/acceptance.json)

The source review confirmed that ShadowServe treats bandwidth-limited KV fetches and that AdaTree adapts speculative tree configuration to serving conditions. Mell addresses multi-GPU KV cache management. Its retrieved record does not establish the per-layer bitwidth allocation raised by the reviewer. The reported research gaps remain hypotheses. [ShadowServe](https://arxiv.org/abs/2509.16857v1) · [AdaTree](https://arxiv.org/abs/2611.38572v1) · [Mell](https://arxiv.org/abs/2501.06709)

The native execution opt-in is `--allow-subscription`. It is for existing first-party sessions after the account owner confirms paid usage credits, paid overages, and auto-reload are disabled or unavailable for both accounts. Requests still count against the included allowance. [Claude plan usage](https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-max-or-ultra-plan) · [ChatGPT credits and auto-reload](https://help.openai.com/en/articles/12642688-using-credits-for-flexible-usage-in-chatgpt-personal-plans)

## Initial acceptance baseline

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

Two independent model groups work on speculative decoding and KV cache policies. The groups swap roles for the prior-art reviews. Each reviewer must cite a newly retrieved work and record overlap, uncertainty, feasibility, and potential impact. The report ranks the reviews by equal-weight scores. Verification resolves identifiers against the hash-pinned corpus and refuses publication when required citations are missing or fabricated. The review scores and descriptions of novelty remain provisional. The corpus contains bibliographic metadata and short abstract excerpts where available. Full-text review, exhaustive search, and experimental confirmation remain outside this acceptance run. Anonymous AI Horde receives only the fixed public exercise, retrieved literature snippets, and outputs generated within that exercise.

Open **Artifacts → Open retrieved literature snapshot** to inspect the search queries, source metadata, and response hashes, including on failed runs. A completed run also displays **Open cited opportunity report**. The CLI runs the same workflow against available keyless document routes.

```sh
python3 -m research_swarm discovery-trial
python3 -m research_swarm discovery-report RUN_ID > research-opportunities.md
python3 -m research_swarm replay RUN_ID
```

Replay rechecks the saved citations and files offline. It does not run the scholarly queries or model generation again. The state directory contains exact run IDs and attempts. See the [recorded acceptance metrics](verification-results/acceptance.json) for the runs performed here.
