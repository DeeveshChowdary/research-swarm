# research-swarm

Run a task through two independent supervisors, delegate its outputs to workers, and publish the result after deterministic verification. The bundled demo needs Python 3.11 or later on macOS or Linux. It makes no network requests and requires no packages or credentials.

## Web dashboard

```sh
python3 -m research_swarm serve
```

Open [the local dashboard](http://127.0.0.1:8765). Enter a research objective and select **Start demo run**. The swarm graph updates as tasks become ready and workers are assigned. Open a task to inspect attempts, including the simulated quota failure and retry. The **Artifacts**, **Logs**, and **Verification** tabs show published files, run events, and check results. Select **Replay checks** to rerun verification against the published hashes.

Demo mode uses mock supervisors and workers to generate a deterministic research worksheet for the submitted objective. It needs no credentials and performs no model calls. The dashboard also shows runs created by the existing CLI when both use the same state directory.

For actual free API calls without an account, open **Model pool → Provider onboarding → Run hosted math trial**. The dashboard verifies anonymous routes on AI Horde, Kilo Gateway, OVHcloud AI Endpoints and Pollinations Classic. Each accepted answer is checked independently before publication. **Hosted free** also accepts custom text objectives once a document-capable route passes its probe. [Free provider checklist and setup](docs/provider-onboarding.md)

For live runs on existing first-party CLI sessions, confirm paid credits, overages, and auto-reload are disabled on both accounts, then start the dashboard with `python3 -m research_swarm serve --config examples/live-providers.json --allow-subscription`. In **Model pool**, choose **Check connections** and then **Benchmark free models**. The page distinguishes catalog reachability, CLI login status, and measured model readiness. Select **Live** and confirm included-allowance usage for the run.

Text objectives create three Markdown deliverables with checks for structure, objective preservation, and cross-references. Semantic review is handled by the supervisors. For project-specific code, math, or benchmark checks, use a custom task manifest through the CLI and follow its run in the dashboard.

The server listens only on the loopback address. Use `serve --port PORT` to choose a different port. The JSON API serves run history at `/api/runs`, per-run status and incremental events at `/api/runs/{id}?after=SEQ`, and pool management at `/api/pool`. Submission, replay, and resume run in the background through the same Python orchestrator.

Open **Research campaigns** to enter an objective, compare sourced ideas, and follow independent workers and reviewers. Campaigns can pin prior research history and continue through a container-isolated CPU experiment after the topic gate. The timeline distinguishes observed execution from imported historical evidence. [Objective-driven tournaments](docs/research-tournaments.md), [tracked Colab and historical pilot](docs/research-campaigns.md)

## Correctness and scientific verification

The dashboard's **Run algorithm experiment** compares code written by independently benchmarked remote models. It verifies the implementations, generated tests and counterexamples and records the number of overlapping attributed API calls. [Algorithm experiment and replay](docs/algorithm-experiment.md)

**Run research discovery acceptance** retrieves arXiv and Crossref records for the bounded inference-efficiency objective. Independent hosted model assignments propose and challenge hypotheses. The verifier requires citations from the retrieved corpus before publication. The report ranks hypotheses as provisional opportunities. [Acceptance workflow, findings, and readiness decision](docs/research-acceptance.md)

`python3 -m research_swarm verify demo` runs a worker, an independent challenger, deterministic validators and an evidence-based supervisor on two competing algorithm implementations, one with a subtle injected bug. `verify suite` runs the adversarial benchmark and `verify mutation` the mutation analysis. New swarm runs record an evidence decision before publication. Add `scientific_checks` to require code or scientific contracts beyond the operator's command checks. Results and counterexamples appear on the dashboard's **Verification** page. A model's approval never makes work verified. [Verification setup and scope](docs/verification.md#integrated-swarm-runs)

## Run the CLI demo

```sh
python3 -m research_swarm demo > /tmp/swarm-demo.json
run_id=$(python3 -c 'import json; print(json.load(open("/tmp/swarm-demo.json"))["run"])')
python3 -m research_swarm status "$run_id"
python3 -m research_swarm logs "$run_id"
python3 -m research_swarm replay "$run_id"
python3 -m unittest discover -s tests -v
```

The task implements exact mean and population variance plus a benchmark. The first worker reports a quota error. The scheduler retries the job with another worker while an independent benchmark task can run in parallel. Three distinct mock workers produce the three deliverables. The verifier compiles the code, checks examples, exhaustively evaluates 780 small integer samples, and checks a 10,000-sample workload against exact expected results. Each check runs twice in fresh directories. Replay checks the published hashes, reruns verification, and compares the receipt without calling a model.

State defaults to `.research-swarm/`. Override it with `--state-dir PATH` before the subcommand or with `RESEARCH_SWARM_STATE_DIR`. Task-manifest runs publish `artifacts/`, `task.json`, and `receipt.json` under `<state-dir>/<run-id>/published/`. Research campaigns save their artifacts and hashes with task checkpoints in SQLite. Repeated demo runs with the same Python version produce identical receipts. Use `history` for the run list and `resume RUN_ID` after interruption or provider cooldown.

To install the CLI, run `python3 -m venv .venv` and `.venv/bin/pip install .`. The resulting entry point is `.venv/bin/research-swarm`.

## How execution works

- Claude Code and Codex each propose a dependency plan from the same task brief. A peer must approve the selected plan. Either supervisor can delegate ordered worker candidates, implement an assignment independently, or request a revision. The orchestrator records objections, lets the author revise the plan, checkpoints rerun tasks and their dependents, and uses rerun verification and both reviews to decide publication.
- The scheduler matches task capabilities to enabled workers, skips models in cooldown or at their concurrency limit, and prefers workers that have yet to fail the task. It uses configured priority and recorded success rate to rank eligible workers. The gateway and the local reservation ledger both constrain quota. The scheduler records model changes and the reason for retrying under a new provider identity.
- Each attempt receives a fresh workspace containing public inputs and the outputs of its declared dependencies. Only declared UTF-8 files can enter the result. OpenHarness runs either in a container or in a scoped Python process with only its built-in read, write, and edit tools. Both options call hosted APIs.
- SQLite records plans, reviews, attempt outcomes, tool events, outputs, and verification receipts. A process lock prevents two runners from resuming the same run. Interrupted attempts get new workspaces and completed checkpoints are reused.
- Only the bundled, byte-checked demo runs executable outputs with host Python. Other verification runs use a credential-free container with networking disabled. The operator supplies all verifier commands and can provide private check scripts separately from the agents' inputs.

## Configure live providers

Use a dedicated gateway with accounts that cannot incur paid overage. Enable free-only models upstream, remove paid connections, and restrict the gateway credential to the approved routes and accounts. Set `inference_mode: "remote_only"`. For a loopback or private HTTP API proxy that forwards exclusively to hosted inference, set `remote_proxy: true`. `free_only: true`, `strict_pinning: true`, and each worker's `cost: "free"` are operator attestations.

1. Build the worker image and fetch the verifier image. Generated code and all verifier commands execute in a network-disabled Docker container with no provider credentials.
2. Configure [OmniRoute](examples/live-providers.json) as the primary gateway. Use a provider-qualified route, disable emergency fallback (`OMNIROUTE_EMERGENCY_FALLBACK=false`), and constrain fallback and aliases with the gateway's key and route policy. The adapter uses the provider-scoped API and checks OmniRoute's dispatch headers rather than the response body alias. It rejects nonzero advertised or estimated cost. If the upstream provider alias differs from its ID, set `provider_alias` to the alias OmniRoute emits and, when needed, use `catalog_id` for the corresponding listing.
3. To use [FreeLLMAPI](examples/free-alternative.json), add its gateway and worker pins or select it as the primary in a separate profile. Use available **unified model groups** with just the approved provider/model in each group and set `single_provider_groups: true`. FreeLLMAPI's ungrouped pin can fall back outside the requested model, so the adapter refuses ungrouped routes before generation. It checks `X-Routed-Via` on every response. A second gateway remains outside the scheduler unless selected as primary or `cross_gateway_failover` is explicitly enabled.
4. Set only the gateway keys required by your profile in the environment. Use `base_url` for the worker container and optional `catalog_url` for the host. For each exact worker, set capabilities, any known context limit, and optional rolling RPM/RPD ceilings. The pool groups matching upstream provider/model pairs across gateways and records availability, tool/JSON/code probes, quotas and failures. Run the probes before scheduling a live task.
5. Use `auth: "session"` and `--allow-subscription` for included first-party CLI allowance. This mode rejects API-key supervisors and rechecks the first-party login before each call. Account-side usage credits, overages, and auto-reload must be disabled by the account owner first. The CLI login checks cannot inspect those settings and consume no model quota. Use the separate `--allow-paid` policy only for explicitly authorized metered execution. [Claude Code plan usage](https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-max-or-ultra-plan) · [ChatGPT credits and auto-reload](https://help.openai.com/en/articles/12642688-using-credits-for-flexible-usage-in-chatgpt-personal-plans)

```sh
docker build --target openharness -t research-swarm/openharness:local .
docker pull python:3.12-slim
python3 -m research_swarm pool --config examples/live-providers.json --benchmark
python3 -m research_swarm run examples/task.json --config examples/live-providers.json --allow-subscription
python3 -m research_swarm resume RUN_ID --allow-subscription
```

The older [combo profile](examples/providers.json) remains readable for legacy catalog inspection. Existing runs and replay remain available. Migrate to exact gateway pins for new live work.

### Three-model coding trial

Add at least three benchmarked, distinct model IDs with the `coding` capability to your provider config. Add a fourth to allow a separately pinned fallback. The trial runs independent run-length encoding implementations against 3,280 executable cases per solution, twice in clean workspaces. It records attempted and observed routing, including explicit fallback, and you can replay the published result without invoking any models.

```sh
python3 -m research_swarm experiment --config examples/live-providers.json --benchmark --allow-subscription
python3 -m research_swarm replay RUN_ID
```

To run the trial with free live workers and scripted supervisors, omit `supervisors` from a copy of the config and start without a native authorization flag. The dashboard labels that run as mixed and each scripted supervisor as mock. Native CLI attempts record the requested CLI model. Gateway attempts also record observed provider and model provenance.

A task manifest has an `objective`, relative `outputs`, and `checks`. Supply optional `inputs` and `verification_inputs` as maps from relative paths to UTF-8 contents. Each check specifies an `id`, `kind`, and command `argv`. Optional fields include `timeout` in seconds, expected `stdout`, and JSON `metrics` with finite `min` or `max` bounds. Use `stable_stdout: false` for timing checks whose values may vary while staying within bounds. Check files and outputs are hashed, and each live run stores the local Docker image IDs used for execution and replay.

## Upstream revisions and licenses

- OpenHarness `0.1.9` supplies `QueryEngine`, the model-client protocol and built-in file tools. The worker image pins the inspected revision. [Source and MIT license](https://github.com/HKUDS/OpenHarness/tree/6007fcc371541e3d37fc617965378b532e194698)
- OmniRoute `3.8.56` supplies the OpenAI-compatible `/v1/chat/completions` gateway, quota preflight, and combo fallback. The configured gateway runs separately. [Source and MIT license](https://github.com/cheaper-inference/OmniRoute/tree/99679d186522c4c4cc555731b9e4530f13a9b1b7)
- FreeLLMAPI supplies the OpenAI-compatible model catalog and grouped model routing. [Source and MIT license](https://github.com/valorisa/FreeLLMAPI/tree/e7b74a563d4e8738e52dfabf8f9945cc8d15fcf5)
- The supervisor adapters use the native headless interfaces. [Claude Code headless](https://code.claude.com/docs/en/headless) · [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)

To test the real OpenHarness tool loop against a local mock gateway, install the pinned upstream into the test environment and run the optional integration test. These tests need loopback networking. The gateway trial uses synthetic server responses and executes only test-authored fixture code on the host. No external model account is used.

```sh
.venv/bin/pip install 'https://github.com/HKUDS/OpenHarness/archive/6007fcc371541e3d37fc617965378b532e194698.tar.gz'
.venv/bin/python -m unittest discover -s tests -p test_openharness.py -v
.venv/bin/python -m unittest discover -s tests -p test_live_gateway.py -v
```

To run the browser checks, install Playwright and Chromium in your test environment. Alternatively, set `SWARM_BROWSER_BINARY` to a Chromium-compatible browser executable.

```sh
.venv/bin/pip install playwright
.venv/bin/python -m playwright install chromium
SWARM_BROWSER_TESTS=1 .venv/bin/python -m unittest discover -s tests -p test_dashboard_browser.py -v
```
