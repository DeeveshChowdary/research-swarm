# research-swarm

Run a task through two independent supervisors, delegate its outputs to workers, and publish the result after deterministic verification. The bundled demo needs Python 3.11 or later on macOS or Linux. It makes no network requests and requires no packages or credentials.

## Web dashboard

```sh
python3 -m research_swarm serve
```

Open [the local dashboard](http://127.0.0.1:8765). Enter a research objective and select **Start demo run**. The swarm graph updates as tasks become ready and workers are assigned. Open a task to inspect attempts, including the simulated quota failure and retry. The **Artifacts**, **Logs**, and **Verification** tabs show published files, run events, and check results. Select **Replay checks** to rerun verification against the published hashes.

Demo mode uses mock supervisors and workers to generate a deterministic research worksheet for the submitted objective. It needs no credentials and performs no model calls. The dashboard also shows runs created by the existing CLI when both use the same state directory.

For live runs, set up the providers below and start the dashboard with `python3 -m research_swarm serve --config examples/providers.json --allow-paid`. Native Claude Code and Codex may bill their accounts. Select **Live** and approve potential charges for each submission or resume. The server keeps credentials in the provider environment. The **Model pool** page edits worker routes, capabilities, priorities, and enablement for future runs. It can refresh the read-only OmniRoute catalog using the configured gateway key. If the worker gateway hostname is only resolvable inside Docker, pass `--catalog-url http://127.0.0.1:20128/v1` with the corresponding host-accessible gateway URL.

Text objectives create three Markdown deliverables with checks for structure, objective preservation, and cross-references. Semantic review is handled by the supervisors. For project-specific code, math, or benchmark checks, use a custom task manifest through the CLI and follow its run in the dashboard.

The server listens only on the loopback address. Use `serve --port PORT` to choose a different port. The JSON API serves run history at `/api/runs`, per-run status and incremental events at `/api/runs/{id}?after=SEQ`, and pool management at `/api/pool`. Submission, replay, and resume run in the background through the same Python orchestrator.

## Correctness and scientific verification

`python3 -m research_swarm verify demo` runs a worker, an independent challenger, deterministic validators and an evidence-based supervisor on two competing algorithm implementations, one with a subtle injected bug. `verify suite` runs the adversarial benchmark and `verify mutation` the mutation analysis. Results appear on the dashboard's **Verification** page. A model's approval never makes work verified. See [docs/verification.md](docs/verification.md).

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

State defaults to `.research-swarm/`. Override it with `--state-dir PATH` before the subcommand or with `RESEARCH_SWARM_STATE_DIR`. Each run publishes `artifacts/`, `task.json`, and `receipt.json` under `<state-dir>/<run-id>/published/`. The receipt includes file hashes, check results and a result hash. Repeated demo runs with the same Python version produce identical receipts. Use `history` for the run list and `resume RUN_ID` after interruption or provider cooldown.

To install the CLI, run `python3 -m venv .venv` and `.venv/bin/pip install .`. The resulting entry point is `.venv/bin/research-swarm`.

## How execution works

- Claude Code and Codex each propose a dependency plan from the same task brief. A peer must approve the selected plan. Either supervisor can take an implementation assignment by returning declared files, and both supervisors review the verified result independently.
- The scheduler matches task capabilities to enabled workers, skips models in cooldown or at their concurrency limit, and prefers workers that have yet to fail the task. It uses configured priority and recorded success rate to rank eligible workers. OmniRoute handles quota-aware routing inside each worker's model or combo.
- Each attempt receives a fresh workspace containing public inputs and the outputs of its declared dependencies. Only declared UTF-8 files can enter the result. Live model clients run in separate Docker containers. The OpenHarness adapter registers its read, write, and edit tools with path restrictions.
- SQLite records plans, reviews, attempt outcomes, tool events, outputs, and verification receipts. A process lock prevents two runners from resuming the same run. Interrupted attempts get new workspaces and completed checkpoints are reused.
- Only the bundled, byte-checked demo runs executable outputs with host Python. Other verification runs use a credential-free container with networking disabled. The operator supplies all verifier commands and can provide private check scripts separately from the agents' inputs.

## Configure live providers

The example requires Docker and an OmniRoute instance you administer. Build the local agent images and fetch the verifier image for the example task.

```sh
docker build --target openharness -t research-swarm/openharness:local .
docker build --target claude -t research-swarm/claude:local .
docker build --target codex -t research-swarm/codex:local .
docker pull python:3.12-slim
```

1. Deploy a dedicated OmniRoute instance with only free-tier or local connections. Disable paid overage at the provider account. Enable free-only model import where supported. Create explicit tool-capable model combos for the worker capabilities in [examples/providers.json](examples/providers.json) with free targets only. Set `OMNIROUTE_EMERGENCY_FALLBACK=false` on the gateway, disable any paid spillover, and restrict the swarm key to the configured routes and connections. The gateway administrator controls upstream billing and must keep those settings in place. [OmniRoute free tiers](https://github.com/cheaper-inference/OmniRoute/blob/99679d186522c4c4cc555731b9e4530f13a9b1b7/docs/getting-started/FREE-TIERS-GUIDE.md)
2. Attach the gateway to a Docker network named `swarm-gateway` with the alias `omniroute`, or set `omniroute.network` and `omniroute.base_url` to match your deployment. Set `SWARM_OMNIROUTE_API_KEY` to the gateway key. The harness accepts only routes in `free_routes`, rejects automatic model aliases, and has no direct provider fallback for workers.
3. Set the Claude Code and Codex model names to models available on your accounts. Supply `SWARM_CLAUDE_API_KEY` and `SWARM_CODEX_API_KEY` through the environment. The native supervisor clients may bill their accounts, so starting or resuming such runs requires `--allow-paid`. For a free-worker smoke run, remove the `supervisors` object from the example config and use `demo --config PATH` to retain the mock supervisors.

```sh
python3 -m research_swarm run examples/task.json --config examples/providers.json --allow-paid
python3 -m research_swarm resume RUN_ID --allow-paid
```

A task manifest has an `objective`, relative `outputs`, and `checks`. Supply optional `inputs` and `verification_inputs` as maps from relative paths to UTF-8 contents. Each check specifies an `id`, `kind`, and command `argv`. Optional fields include `timeout` in seconds, expected `stdout`, and JSON `metrics` with finite `min` or `max` bounds. Use `stable_stdout: false` for timing checks whose values may vary while staying within bounds. Check files and outputs are hashed, and each live run stores the local Docker image IDs used for execution and replay.

## Upstream revisions and licenses

- OpenHarness `0.1.9` supplies `QueryEngine`, the OpenAI-compatible streaming client, and built-in file tools. The worker image pins the inspected revision. [Source and MIT license](https://github.com/HKUDS/OpenHarness/tree/6007fcc371541e3d37fc617965378b532e194698)
- OmniRoute `3.8.56` supplies the OpenAI-compatible `/v1/chat/completions` gateway, quota preflight, and combo fallback. The configured gateway runs separately. [Source and MIT license](https://github.com/cheaper-inference/OmniRoute/tree/99679d186522c4c4cc555731b9e4530f13a9b1b7)
- The supervisor adapters use the native headless interfaces. [Claude Code headless](https://code.claude.com/docs/en/headless) · [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)

To test the real OpenHarness tool loop against a local mock gateway, install the pinned upstream into the test environment and run the optional integration test. It needs loopback networking.

```sh
.venv/bin/pip install 'https://github.com/HKUDS/OpenHarness/archive/6007fcc371541e3d37fc617965378b532e194698.tar.gz'
.venv/bin/python -m unittest discover -s tests -p test_openharness.py -v
```

To run the browser checks, install Playwright and Chromium in your test environment. Alternatively, set `SWARM_BROWSER_BINARY` to a Chromium-compatible browser executable.

```sh
.venv/bin/pip install playwright
.venv/bin/python -m playwright install chromium
SWARM_BROWSER_TESTS=1 .venv/bin/python -m unittest discover -s tests -p test_dashboard_browser.py -v
```
