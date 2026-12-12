# Hosted free inference

`inference_mode: "remote_only"` is the default and only supported inference mode. The orchestrator rejects local runtime IDs, model files, common local server endpoints and unsupported gateway adapters. The worker and verifier never pull model weights. A localhost gateway is allowed with `remote_proxy: true` when it exclusively proxies hosted APIs. That flag describes how you deployed the gateway. Run the gateway without local backends, routing shortcuts, paid credentials or eligible paid fallback routes.

## Try the public swarm

```sh
python3 -m research_swarm serve
# Or start a trial from the CLI and view it on the same dashboard
python3 -m research_swarm remote-trial --workers 10
python3 -m research_swarm replay RUN_ID
```

The dashboard discovers and benchmarks four supported keyless hosted APIs. **Model pool → Run hosted math trial** sends the fixed public prompts bundled with the trial. It needs no login, gateway install or container. Every task uses a fresh workspace, and replay checks saved artifacts and exact arithmetic offline. [Provider onboarding and current quotas](provider-onboarding.md)

The December 12, 2026 trial `7919d90b68494736` verified three solutions using `koboldcpp/Llama-3.2-3B-Instruct`, `koboldcpp/Qwen2.5-1.5B-Instruct`, and `koboldcpp/Apertus-v1.5-8B`. The checker rejected an initial wrong answer and the orchestrator requested a revision from the same model. The execution stage recorded four hosted calls, 253 reported tokens, no failed HTTP calls, and 25.37 seconds for three accepted outputs. Preflight is separate. Five routes were probed, one returned HTTP 400, and one completed without a verified exact answer. Native Claude Code and Codex generation was skipped because their authenticated sessions were not established as zero-cost. Their scripted stand-ins are labeled mock.

## Optional gateway and native CLI setup

The [account checklist](provider-onboarding.md) lists the supported direct-provider paths. Existing OmniRoute and FreeLLMAPI profiles can also add workers to **Hosted free**. Configure exact hosted routes and rate ceilings in the gateway. Use a single eligible provider/model in each FreeLLMAPI unified group. Set the gateway key in the environment or in the dashboard, and run **Check connections** and **Benchmark free models** to measure the OpenHarness route.

Claude Code and Codex use the respective authenticated native CLI sessions. Their account billing and overages could not be established as zero-cost, so the default blocks generation. Native execution requires a separate explicit cost opt-in.

## Capacity, isolation and history

Select 10, 25, 50 or 100 as an upper bound. The scheduler also caps active workers by host CPU and memory, provider request reservations, and ready dependency tasks. An unconfigured provider concurrency cap defaults to one. Configure `provider_concurrency`, `provider_rpm`, and `provider_rpd` for provider-wide limits and `rpm` and `rpd` for per-model ceilings. Keep all orchestrators that share quota on the same state directory. Little parallel work or one anonymous provider can result in fewer concurrent agents.

To run OpenHarness without a worker image, install the project and the pinned OpenHarness package in one virtual environment and set `worker_runtime: "process"` in the gateway entry. Remove `image` and `network` from that gateway entry. The scoped process reads and writes only declared files through trusted built-in tools and never executes generated code. Python verification of generated code still uses the pinned network-disabled verifier image. The public math trial treats model responses as data.

Before the remote-only requirement was added, the local setup pulled `qwen3:4b`, `llama3.2:3b`, and `granite3.3:2b` (about 6 GB combined). The pre-existing Ollama service was left alone, and the trial is recorded separately from hosted runs. To reclaim the space, remove only those three tags using your existing Ollama application's model manager. Keep the pre-existing `llama3:8b` and other unrelated models or application data.
