# Run an objective-driven research campaign

Start the local dashboard with the existing authorized first-party Claude Code and Codex sessions. Point it at a local checkout of your research archive if you want prior negative results and the research index in the supervisors' context.

```sh
python3 -m research_swarm serve --allow-subscription --cached-providers \
  --research-repo ../independent-research
```

Open [Research campaigns](http://127.0.0.1:8765/#campaigns), enter an objective, and optionally supply initial topics. The included-allowance confirmation is required. The **Topic board** compares mechanisms, citations, independent challenges and falsification tests. **Agent hierarchy** groups actual task assignments by their delegator and shows exact model IDs, provider request windows and known configured quotas. **Tasks and GPU**, **Activity log**, and **Artifacts** expose recorded operations, errors, checkpoints, and downloads. Dark mode follows the browser preference and can be toggled in the header.

The local archive is pinned by commit and artifact SHA-256. A bounded excerpt of the operator's intended research archive is sent only to the existing first-party supervisor sessions. The public objective and public literature metadata are sent to free hosted workers. The startup setting `--cached-providers` avoids background model probes while a bounded campaign is using the pool. **Check connections** can still trigger operator-directed probes.

## What the scheduler does

1. Pin the archive and request independent discovery plans. The user seeds and viable supervisor alternatives form a persistent task graph.
2. Retrieve public sources for each lane, including a bibliographic search and known close papers when applicable. Other lanes can progress when one source or provider fails.
3. Assign proposals and adversarial reviews to distinct model identities. Reviews require an independently retrieved citation absent from the proposal. Routing changes and retries are recorded through the existing attempt store.
4. Rank structurally verified proposals by independent novelty evidence, feasibility and impact. Both supervisor reviews must approve a lane to clear the experimental gate. A candidate may remain under consideration if one supervisor's independent decision is missing or if the two disagree.
5. Publish the provisional shortlist and exact rationale. Replay independently validates citation membership, frozen artifacts, the ranking, and the approval rule without making a model or paper request.

Concurrency is bounded by user worker slots, local execution capacity, task dependencies, provider ceilings and rolling request limits. The worker limit can reach 128, and a separate durable free-call budget applies to attempted remote assignments, including interrupted attempts. A high ceiling is available capacity to schedule against, with actual concurrency reported by recorded calls. Provider responses and the local ledger supply quota evidence. Subscription balance records remain unavailable when the first-party CLIs do not expose them.

**Pause after active tasks** stops further dispatch once current work settles. The server resumes interrupted tournaments from verified checkpoints when it restarts with included subscription authorization. Explicitly paused and blocked runs wait for an approved resume. An attempt that was underway when the process exited is marked interrupted and remains in the history.

## Optional experiments

Pass `--experiment-image` with a locally installed Python verifier image. The dashboard resolves it to an immutable image ID. The **Continue to a container-isolated CPU experiment** option adds design, independent cases, implementation, exact comparison, reproduction, and publication assessment stages. A lane first has to pass the independent topic gate. Candidate code sees the contract while the baseline and frozen expected answers remain separate. Execution uses a network-disabled container and empty secret context with hard runtime limits. The comparison distinguishes actual answer errors from algorithm-reported cost proxies. It supports bounded CPU-testable subproblems.

The Colab view preserves tracked standard T4 allocation, device details, results and cleanup from the existing authorized notebook controller. A topic tournament stops at the selected objective and does not automatically allocate a GPU. A follow-up GPU study needs an actual matched protocol, authorization for its scope, and available free GPU resources. [Tracked Colab setup](research-campaigns.md#colab), [official usage limits](https://research.google.com/colaboratory/faq.html).

The tournament publishes a research opportunity assessment. A citation membership check provides traceability to retrieved evidence. It cannot establish absence of prior art or performance gains. Read each proposed falsifier and independent objection before starting a full study.
