# Correctness and scientific verification

`research_swarm/verification` decides whether a piece of work is **verified**, **rejected** or **inconclusive** from recorded
evidence. A model saying "looks good" is never evidence. Everything runs offline, with the Python standard library only, and in
credential-free sandboxes.

## Statuses and acceptance rules

| Status | Meaning |
| --- | --- |
| `verified` | Every machine-checkable obligation passed and nothing is unresolved. The report states an assurance level. |
| `rejected` | A deterministic check failed, usually with a counterexample that can be replayed. |
| `inconclusive` | Something needed is missing, external or a matter of human judgment. Assurance is reset to `none`. |

Assurance levels, weakest to strongest: `none`, `consistent`, `tested`, `recomputed`, `exhaustive`, `proved`. Each finding is
classed `machine`, `external` or `human`, so facts that can be checked are kept apart from claims that need outside evidence or a
person. Novelty claims need `proved` assurance, so they can never be verified.

The supervisor (`supervisor.py`) applies seven numbered rules to the reports. Each decision records which rules fired, a SHA-256
of the evidence and every model opinion.

| Rule | Requirement |
| --- | --- |
| R1 | No deterministic validator rejected the work. Any rejected report gives `rejected`. |
| R2 | Every required contract produced a report. |
| R3 | Every report is itself `verified`. An inconclusive report is never rounded up. |
| R4 | Evidence quality reaches `min_evidence_tier` for every report. |
| R5 | Empirical and scientific contracts reach their minimum assurance (`recomputed`, or `tested` for re-executed experiments). A model approval can never stand in for it. |
| R6 | Untrusted code ran with at least the required isolation. |
| R7 | No unanswered model objection. An objection can only downgrade `verified` to `inconclusive`, never cause rejection. |

Model opinions are stored with the decision and never counted. There is no voting.

## Contracts

| Contract | Module | Machine-verifiable | Left open |
| --- | --- | --- | --- |
| Code | `code_check.py`, `generators.py` | Examples, seeded properties with shrinking, metamorphic relations, exhaustive small scope, differential testing against a trusted oracle, two-run determinism under different hash seeds | An unverified reference is not an oracle, so it gives `inconclusive` |
| Math | `math_check.py` | Exact `Fraction` rational-function identities, derivative and limit checks, side-condition obligations, a safe recursive-descent parser (no `eval`) | Steps the parser cannot read |
| Statistics | `stats_check.py` | Recomputed Welch t, p-values (incomplete beta), a permutation cross-check (advisory), Bonferroni, TOST equivalence, power, pseudoreplication through cluster ids | Claims with no raw data |
| Benchmark | `benchmark_check.py` | Exact, near-duplicate, group, temporal and fit-on-eval leakage, label purity, manifest hash, performance-claim checks, reproduction in two fresh sandboxes | Environments that cannot be re-run |
| Claims | `claims.py` | Hash binding of evidence, assertion lookup, contradictions, cycles, dependency propagation (a claim resting on a rejected result is rejected) | Evidence that is external |
| References | `references.py` | Offline corpus check of authors, title, year, venue and identifier | Anything outside the corpus is `inconclusive`, never "fabricated" |

## Workflow

`workflow.py` implements the loop the task asked for:

1. A worker proposes an implementation (`ModelWorker`).
2. An independent challenger proposes counterexamples (`ModelChallenger`). Challenger inputs are only candidates. The trusted side
   computes the expected value, and the sandbox returns raw values only.
3. The deterministic validators run in the sandbox.
4. A failure goes back to the worker with the counterexample. The revision is retested from scratch.
5. The supervisor decides from the recorded evidence.

The demo (`research-swarm verify demo`) uses two competing longest-strictly-increasing-subsequence implementations (an O(n log n)
patience-sorting version and an O(n^2) dynamic program). The patience version uses `bisect_right` instead of `bisect_left`, which
passes every published example but breaks on duplicates. The challenger's inputs and the generated cases find it and shrink it to a
minimal counterexample. In the first scenario the worker revises, the revision is retested and the supervisor verifies it. In the
second the same bug gets no revision budget and is rejected even though a scripted reviewer model approved it. Reports,
tests and counterexamples are saved as JSON under `<state>/verification/runs/<id>/`, and `replay` re-runs the stored
counterexamples.

## Sandbox

`sandbox.py` has two backends:

* `restricted`: a host subprocess with an empty environment, `rlimit`s, a temporary working directory and an audit-hook guard
  (`_guard.py`) that blocks network, subprocess and filesystem escapes. This is hardening, **not a security boundary**.
* `container`: runs the same case runner under Docker with no network. It is implemented but **untested** here, because no
  container runtime was available.

## CLI

```
research-swarm verify demo
research-swarm verify suite [--splits dev,heldout]
research-swarm verify mutation
research-swarm verify artifact FILE.json
research-swarm verify replay RUN_ID
research-swarm verify list
```

Output goes under `--state-dir` (default `.research-swarm`), in `verification/`, `suite.json` and `mutation.json`.

## Dashboard

The dashboard has a **Verification** page, backed by read-only routes in `verification/api.py`:
`/api/verification`, `/api/verification/runs/<id>` and its `/artifact` and `/replay` parts. It shows status per task, tests
passed and failed, counterexamples, evidence quality (assurance), reproducibility, unresolved claims, supervisor disagreements,
and the last suite result. The page builds the DOM with text nodes only.

## Integration with the model gateway

The verification code does not import the model gateway. The seam is the `ModelClient` protocol in `workflow.py`:

```python
class ModelClient(Protocol):
    identity: dict                       # {"provider": ..., "model": ...}
    def complete(self, system: str, prompt: str) -> str: ...
```

* `GatewayClient(gateway, worker, audit)` adapts `research_swarm.gateways.Gateway.chat(worker, body, audit)` without changing it.
  Strict pinning, free-only enforcement and provenance auditing stay in the gateway.
* `ModelWorker` and `ModelChallenger` take a `ModelClient`. The workflow records a `workflow.independence_violation` finding when worker and challenger are not independent (policy level `model` by default).
* `ScriptedClient` is the deterministic stand-in used by the tests and the demo.
* `evaluate_reports(subject, reports, policy, opinions)` takes `ModelOpinion`s from any reviewer model. They are stored and shown,
  and can only downgrade.

To use real models, build one `GatewayClient` per role from Codex's worker records and pass them to `VerificationWorkflow`.

## Results

Reproduce: `research-swarm --state-dir out verify suite` and `research-swarm --state-dir out verify mutation`. Saved copies are in
`docs/verification-results/`.

### Adversarial suite

12 code problems (6 dev, 6 held-out) with correct and buggy implementations, and 113 scientific artifacts (61 dev, 52 held-out).
In total there are 104 flawed and 45 valid units.

| System | Detection (code, rejected) | False alarms |
| --- | --- | --- |
| full pipeline | 100% (12/12) | 0% |
| adversarial-only | 100% | 0% |
| random-only | 91.7% (dev 83.3%, held-out 100%) | 0% |
| examples-only | 0% (every bug passes the published examples) | 0% |
| model-approval baseline | 0% (104 false-verified) | 0% |

The full pipeline detects 104/104 flawed units, with 0 false-verified, 0 false alarms and 0 status mismatches. The required
finding codes were present in every flawed science case.

### Mutation analysis

Every correct implementation was mutated by AST operators (comparison flips, arithmetic swaps, constant +/-1, and/or flips, dropped
`not`), up to 6 per implementation with a fixed seed. An independent battery (2000 random inputs with a different salt, plus the
exhaustive small scope, checked against the trusted oracle) separated the 90 non-equivalent mutants it killed from 5 survivors,
which were excluded from the denominator.

| Strategy | Kill rate (all) | Dev | Held-out |
| --- | --- | --- | --- |
| examples-only | 82.2% | 82.3% | 82.0% |
| random-only | 100% | 100% | 100% |
| adversarial-only | 100% | 100% | 100% |
| full | 100% | 100% | 100% |

The full pipeline missed none of the 90. Read this with care:

* The mutants are mostly gross defects, so this experiment does not separate random from adversarial generation. The hand-built
  suite does (random-only 91.7%, dev 83.3%).
* Examples-only kills 82% because many mutations crash or change the published examples. The subtle bugs in the hand-built suite
  all pass the examples, and examples-only detects 0% of them.
* The battery that defines "non-equivalent" uses random and exhaustive inputs, which favours strategies that also use them. The 5
  survivors may be real but very rare defects, or equivalent mutants.

Raw rows are in `docs/verification-results/mutation.json`.

## Failures found and fixed while building this

* **Detector gap in claims.** A claim citing a rejected verification result was only marked unsupported. It now gets the blocking
  finding `claim.unsupported_dependency` and is rejected.
* **My own case errors.** Several dev cases were wrong (data for the tiny-sample case, a p-value, `allowed_features`, an expected
  code). They were fixed in the cases, not in the detectors.
* **The held-out split was not untouched.** After the first held-out run, three held-out cases had errors of mine (manifest schema,
  first-author string, a novelty case that was expected to verify). I corrected the cases and reran. The 100% held-out figure is
  therefore a post-correction result, and these corrections should be read as dev-style tuning.
* **The suite is hand-built by the author of the detectors.** A perfect score here shows the detectors catch what I thought of.
  The mutation analysis was added because of this concern.
* **Permutation test cross-check.** It is advisory (stored as a metric), not blocking, because a Monte Carlo estimate should not
  override the analytic p-value.
* **Supervisor detail strings** ran together in rule R1. Fixed.

## Limitations

* The restricted sandbox is not a security boundary, and the Docker backend is untested. Do not run hostile code on a machine you
  care about.
* The reference check uses an offline corpus. It cannot say a reference is fabricated, only that it is not in the corpus.
* Novelty and prior-art claims are never verified. They stay `inconclusive` with an external or human obligation.
* The statistics contract recomputes from supplied data. It cannot know whether the data were collected honestly.
* Mutation operators are a small fixed set. Survivors are excluded from the denominator, which can flatter the strategies if a
  survivor is a real but rare defect.
* The workflow was exercised with scripted models. No live model was used.

## Integrated swarm runs

The orchestrator still executes the operator's existing command checks twice on the exact staged outputs. New runs also record a rule-based evidence decision. A successful command receipt alone cannot publish an output that failed a declared scientific contract or has an unanswered objection. The dashboard keeps execution provenance separate from evidence status. A free-text report with structural acceptance checks has the scope **Operator checks only**. Its research claims remain unverified.

Add `scientific_checks` to a task manifest to require typed evidence. A code check names a declared top-level Python output, a function, bounded integer or integer-list argument generators, and a trusted oracle file from `verification_inputs`. Candidate files and their explicitly declared support files run separately from the oracle. The operator's private files stay out of worker and challenger prompts. A statistical, math, benchmark, reproducibility, claims or reference check names a JSON output and the required artifact kind. Claims and references must bind to operator-owned evidence. You can also supply trusted data or provenance for statistics and benchmarks. Recomputing values cannot establish how the underlying observations were collected.

The coding trial adds scientific contracts to all three candidate files. Claude Code and Codex can challenge one another. When no native supervisor is enabled, the orchestrator uses a distinct benchmarked model through the pinned gateway for the challenge. A challenger can supply bounded inputs only. The deterministic verifier derives expected values, returns counterexamples, and retests the current artifacts and retained regression inputs after revision. The integrated scheduler permits one result revision round. Missing independent challenge inputs keep the code contract inconclusive.

Open **Verification** from a swarm run to see the contract reports, challenged inputs, verdict and counterexamples for each round. Use `research-swarm replay RUN_ID` for a successful integrated run. It reruns both verification layers with the saved challenges in the pinned verifier image without making model calls. Older swarm receipts use their original replay path. Standalone demo, suite and mutation records still use `research-swarm verify`.

### Validation environment

The local gateway tests advertise and return synthetic models and are labeled **Simulated**. Set `simulation: true` in the gateway config when operating a synthetic endpoint. The standalone LIS demo uses scripted **Mock** agents. A configured gateway is **Provider unverified** for a run until actual generation is recorded. Login status alone does not establish live generation.

The combined test harness routes through OpenHarness and synthetic OmniRoute and FreeLLMAPI endpoints. It uses only test-owned programs when substituting host execution for Docker. The real integration requires a Docker runtime, dedicated zero-cost model gateways, authorized credentials and explicit opt-in for native supervisor generation. No external model generation was used to validate this integration.
