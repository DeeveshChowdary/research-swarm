# Multi-provider algorithm experiment

In **Model pool → Provider onboarding**, choose **Benchmark coding and tools** to probe the currently reachable model routes. The benchmark tests code on independent inputs, checks an exact reasoning answer, validates JSON, and checks whether the model emitted the requested tool call and arguments. The benchmark tool records data only. Coding admission requires the first three checks to pass. A route can implement an algorithm even when its API cannot call tools. Each probe respects the same free-only provider quota as a run.

Choose **Run algorithm experiment** to schedule the currently available coding-qualified routes. At least two independent providers are required to start. Slots are assigned across providers before extra slots go to other models on the same provider. A failing route can retry on an eligible alternate, and attempts record both identities. A configured worker limit is an upper bound. Current quotas, ready tasks, and measured overlapping calls determine actual concurrency.

The experiment asks for implementations of two sequence algorithms, along with three tests per candidate and an input that refutes a specified faulty heuristic. Models return a small, Python-shaped program as JSON. The verifier parses that program into data and interprets only bounded operations. The interpreter has no imports, network access, filesystem operations, shell, native loading, or access to credentials. It does not execute generated Python. Other code-verification workflows retain their original isolation policies.

The independent oracle enumerates contiguous slices. Each candidate is checked twice on the declared exhaustive domain (all 1,093 lists of length at most six over −1, 0 and 1), on 48 seeded cases extending to length 32, and on the candidate's proposed tests and witness. Invalid tests or witnesses reject the submission even if its implementation computes correct answers. The rejection report is available during a revision. The trial publishes artifacts only after every required report verifies. Older failed attempts remain visible.

After benchmarking an anonymous pool, the same experiment can run from the CLI:

```sh
python3 -m research_swarm algorithm-trial --workers 10
python3 -m research_swarm replay RUN_ID
```

The run records exact model IDs, retry history, reported tokens, and the peak number of overlapping, successfully attributed API requests. Replay rechecks the published artifact hashes and recalculates scientific evidence without inference.

The recorded December 12, 2026 run `e50494ff0d394524` used AI Horde's `Qwen/Qwen3.8-Flash-Next` and Pollinations Classic's `gpt-6-luna-classic`. Two attributed API requests overlapped. The independent oracle rejected the first increasing-run implementation on `[-1, 0]`. The revised candidate and the alternating-parity candidate passed 2,298 checks in total. The run took 57.9 seconds and replayed offline. Earlier trial runs also recorded response-format errors and a provider 402. The experiment used zero paid inference.

Both final artifacts in that run came from Pollinations after retry. To compare independently verified work from the two providers, use `research-swarm algorithm-evidence ed7ff0bee7f440fe e50494ff0d394524`. The comparison rechecks saved candidates and their recorded provider/model attribution. It includes the earlier verified Qwen increasing-run solution even though another slot exhausted its retry budget in that run. The dashboard shows the source run and attempt for every candidate and exposes the verified artifacts and their hashes.

Provider diagnostics distinguish catalog health from inference. A denial on the catalog suspends scheduling for that provider without clearing its connection. A recognized account, region, model or permission code is recorded by category. The server discards all other upstream response text. A bare 403 is reported as an unspecified access denial. [Groq error codes](https://console.groq.com/docs/errors) · [Groq model permissions](https://console.groq.com/docs/model-permissions)

The coding trial uses scripted supervision under the zero-cost policy. Signed-in Claude Code or Codex sessions do not prove cost-free inference entitlement. Existing provider keys stay in the dashboard process where they were entered. Keep a connected dashboard running if you start a second instance to inspect or replay a shared run database.
