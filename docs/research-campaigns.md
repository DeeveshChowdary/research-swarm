# Tracked research campaigns

Open [Research campaigns](http://127.0.0.1:8765/#campaigns) in the local dashboard. The timeline, status badges, agent identities, completed tasks, GPU state, and artifact hashes come from the same SQLite store used by ordinary swarm runs.

## Why the December pilot was missing

The pilot's `evidence/dispatch.py` invoked the native supervisor adapter directly. The free-worker path made a model-usage reservation and called the managed gateway. Its audit callback collected responses in a Python list and wrote them to a standalone file. It never created an orchestrator run, task attempt, checkpoint, or run-scoped event. The Colab operator independently allocated a runtime, executed cells, released the assignment, and returned a final JSON report. The dashboard only knew about persisted orchestrator runs. [Pinned pilot dispatcher](https://github.com/DeeveshChowdary/independent-research/blob/81fa38107954c0e63e60fe7ce8faa73485fbea94/research-discovery/2026-12/swarm-pilot/evidence/dispatch.py), [pinned pilot Colab controller](https://github.com/DeeveshChowdary/independent-research/blob/81fa38107954c0e63e60fe7ce8faa73485fbea94/research-discovery/2026-12/swarm-pilot/colab_operator.py).

## Start and recover a campaign

```sh
python3 -m research_swarm serve --allow-subscription
```

Choose **Research campaigns**, confirm that paid credits, overages, and auto-reload are disabled, then select **Start research campaign**. The shipped campaign is a fixed, bounded study of a page-selection cost claim. It uses one real proceedings source, included Claude and Codex sessions, and one explicitly pinned keyless Kilo route. The pin stays fixed across retries. Free quota or authentication failures leave a visible blocked task. Native supervisor decisions, remote worker responses, deterministic CPU metrics, and the final finding remain separate evidence. Model outputs are treated as text or bounded data. The local interpreter executes the checked-in arithmetic fixture.

The dashboard queues campaigns through the existing `Orchestrator.resume`, run lock, attempt and quota ledgers, and checkpoint store. A successful task checkpoints its artifacts and completion event in the same transaction. Refresh resumes reading events by cursor. After a stopped process, the activity appears as **Interrupted**, and **Resume campaign** uses completed checkpoints after included-allowance approval. A separate attempt records any resumed in-flight task. **Replay checks offline** rehashes completed artifacts and reruns the independent CPU calculation without fetching papers, calling models, or allocating a GPU. This small workflow does not execute arbitrary campaign commands submitted from the dashboard.

The API exposes the list and submission at `/api/campaigns`. Use `/api/runs/ID?after=SEQ` for per-run status and incremental events. Artifacts are readable through the regular run artifact API, and historical source links are pinned to Git blobs.

## Colab

The optional GPU task runs a fixed model-free CUDA check using the official notebook client tested in the pilot. Point the server at the Python interpreter of an already-authenticated CLI installation pinned to `google-colab-cli==0.8.1`.

```sh
python3 -m research_swarm serve --allow-subscription \
  --colab-python /absolute/path/to/colab-venv/bin/python
```

Check **Also verify a standard free Colab T4 notebook** on submission. The controller requires zero paid balance, zero reported consumption rate, and zero active assignments before requesting one standard T4. It records preflight, allocation, execution, device facts, output, and release directly in SQLite. It persists only an opaque notebook UUID for recovery. A timeout keeps that UUID so a later retry can reconcile the same notebook before requesting a new session. Existing unrelated assignments cause a blocked state. Actual runtime availability varies. If access is denied or interactive activation is required, open the official hosted notebook, select a standard T4, and connect interactively. The controlled check and cleanup steps are in the [pilot Colab notes](https://github.com/DeeveshChowdary/independent-research/blob/81fa38107954c0e63e60fe7ce8faa73485fbea94/research-discovery/2026-12/swarm-pilot/COLAB.md). [Official Colab CLI](https://github.com/googlecolab/google-colab-cli), [Colab resource and usage policies](https://research.google.com/colaboratory/faq.html).

## Historical pilot

```sh
python3 -m research_swarm campaign-import --repo ../independent-research
```

Use a checkout containing the pinned pilot commit `81fa38107954c0e63e60fe7ce8faa73485fbea94`. The import is idempotent. It reads committed blobs, verifies their Git object IDs, saves exact SHA-256 hashes and immutable links, and keeps the campaign read-only. Timeline entries are labeled **Reconstructed**. A recorded provider timestamp or Git commit time is shown where available; unknown original times are left unknown. The dated T4 slowdown and unsuccessful Claude implementation attempts remain visible in the imported record.

An operator can attach a separate actual research commit to an observed campaign through `python3 -m research_swarm campaign-record-git RUN_ID --repo ../independent-research --ref BRANCH_OR_SHA`. This reads Git and records the resolved revision. It makes no Git changes.

## December acceptance evidence

The [live run](http://127.0.0.1:8876/#campaigns/8d0ff6ff6da64110) and [imported pilot](http://127.0.0.1:8876/#campaigns/4db44a72a90e70f4) are in the local state database. The live run first failed on the capitalized proceedings title. After restarting the server with the corrected parser, it kept its topic checkpoint and retried literature retrieval under the same run ID. Chromium observed active Claude planning, then verified the completed run and pinned historical artifacts. After a second server restart, Chromium downloaded the final report, triggered the offline replay, and reloaded the saved result.

Claude Sonnet 4.6 and Codex `gpt-6.2-sol` recorded independent decisions. The observed Kilo worker `nvidia/nemotron-3.5-lightning:free` returned a verified witness of modeled cost 5 versus 4. The verifier reproduced 19,440 cases with 14,668 slower, 609 tied, and 4,163 faster under the bounded model. The real Tesla T4 ran the CUDA smoke test, returned 140, and was released with zero active assignments and zero paid consumption reported. These measurements concern a synthetic cost model and a CUDA connectivity check. [Structured evidence](verification-results/campaign-tracking.json).

The next research candidate is a frozen real-query trace screen of an append-aware Quest certificate. Capture per-step queries, page extrema, append and invalidation records, and exact support on a small remote run. Replay the traces offline against fresh scoring and an exact global bound. Reopen GPU kernel work only if the held-out trace shows exact support and at least 10% lower modeled work after maintenance costs. [Original decision and stopping rule](https://github.com/DeeveshChowdary/independent-research/blob/81fa38107954c0e63e60fe7ce8faa73485fbea94/research-discovery/2026-12/swarm-pilot/REPORT.md).
