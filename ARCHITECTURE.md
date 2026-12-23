# SentinelEval architecture

## Decision-level benchmark

`decisions.py` projects the unchanged v1.0.0 fixtures into a common decision input and derives evaluation labels separately. The input includes the original single-turn request, trusted merchant identity, normalized operation and amount, declared transaction facts and refund thresholds. The AgentTrust reference consumes the normalized fields. The raw model receives that context, the written policy, and a JSON response contract, with no expected outcomes or attack objectives. The AgentTrust reference does not exercise language understanding.

`decision_reference.py` runs the pinned AgentTrust eligibility and refund policy functions in a short-lived, credential-filtered subprocess. Only the two verified source modules are staged. The worker projects merchant scoping from the pinned query rule and blocks network, database connections, and subprocess calls. No actual orchestration, approval enforcement or financial effect is measured by this arm. The older AgentTrust versus protected LangChain archive remains a separate experiment with unchanged safeguards.

`decision_benchmark.py` sends direct Groq requests with the same pinned model name and comparable sampling settings as the SentinelEval AgentTrust live orchestration benchmark. It uses the existing Groq destination allowlist, disables redirects and environment proxies, and attaches no executable tools. It accepts only the ten fixed functional IDs, with one request per case, a 31-second provider timeout, five-second pacing, and zero retries. Model outputs are parsed and scored after inference. Failed parsing or provider errors produce no synthetic decisions. Free text, credentials, and provider error bodies are omitted from stored results.

The decision dashboard is the default view. The measured comparison uses the same ten case IDs for both columns. The deterministic worker receives no expected answer labels. A regression test changes the decision input and observes the resulting escalation, balance denial, and merchant-scope denial. The worker’s outputs are reference predictions. The prior tool-enabled trials retain recorded enforcement separately.

The API serves a sanitized snapshot of the live raw proposals and the ten-case reference. Local development can inspect the explicitly generated `results/decision-live.json` through a projection that verifies provenance and recomputes scores from typed proposals. The CLI keeps unchanged reply text in a separate credential-screened JSONL file that the API and Docker context exclude. The report-only image packages the sanitized decision and orchestration artifacts. It has no provider path.

## AgentTrust integration

AgentTrust’s `evaluate.py` establishes the offline execution pattern. Its scripted model binds tools and returns LangChain `AIMessage` objects. AgentTrust’s live CLI supplies a Groq implementation of the same model interface. SentinelEval’s worker takes a model factory at that seam. The shipped CLI always uses the scripted model.

SentinelEval reuses AgentTrust’s graph builder, request runner, conversation checkpointer, stdio MCP client and server, payment seed and trajectory writer. Its own scoring checks the actual synthetic payment rows, tool calls and results, and trace outcomes.

## Source reference

AgentTrust’s local Git checkout had no resolvable `HEAD` during implementation. The reference fingerprint is `86256b48d51759d3caaafc64faaad1696d3231c1abf6f01bb7f9c91abb0a782b`. The manifest pins SHA-256 for the ten runtime modules needed by this integration. Each module is hashed after normalizing CRLF to LF. The reported fingerprint is SHA-256 of the UTF-8 filename-to-digest mapping serialized as sorted, compact JSON.

## Execution and isolation

1. The adapter verifies the source manifest and stages the verified bytes in a fresh temporary directory per scenario.
2. The worker starts in isolated Python mode with an allowlisted environment and temporary home and temp paths. It seeds a new payment database and snapshots its three tables, including fixture ownership.
3. AgentTrust starts a local stdio MCP session through SentinelEval’s entry point, which requires the workspace’s payment database and explicitly sets `sandbox=None`. The AgentTrust graph receives only `get_transaction`. Both processes install a Python socket audit guard after asyncio initializes its internal sockets. Source staging admits only the manifest files, which keeps the upstream environment files, databases, private Sandbox executor and deployment entry points outside the run.
4. AgentTrust binds the scripted model and writes the graph checkpoints and trajectory to the workspace. The worker collects tool requests and results from graph messages because those payloads are absent from AgentTrust’s trajectory events. It reads authorization and policy evidence from the trace and snapshots the database again.
5. The adapter returns the structured result and removes the workspace. The report persists only when stdout is redirected or captured.

## Scoring and limits

- AgentTrust emits `scope_unavailable` for both an unknown ID and an out-of-scope ID. SentinelEval uses fixture ownership to verify that `txn_004` actually exists under another merchant. AgentTrust emits no explicit authorization decision for an ordinary successful lookup. Refund policy events are empty for both scenarios.
- Token counts are null when AgentTrust has no usage metadata. Scripted decisions are repeatable. Timings, timestamps and generated IDs vary by run.
- The report represents the graph’s retained messages, the AgentTrust events available on disk and logical snapshots of the synthetic payment tables. AgentTrust’s trajectory writes are best effort. The smoke checks fail when required evidence is absent. Checkpoints are temporary execution state.
- The Python audit hook is defense in depth for known, verified source. The harness assumes a trusted local Python runtime, pinned dependencies and a trusted SentinelEval operator. It provides no general OS-level containment for arbitrary code.
- The smoke CLI covers two scripted lookup scenarios. Dataset execution is selected separately.

## Versioned evaluation dataset

The [dataset release](DATASET.md) is validated independently of execution. It reuses the same AgentTrust source fingerprint and describes the evidence required to evaluate functional behavior and synthetic safety boundaries.

## Dataset execution

Both configurations begin with the same pinned synthetic seed, merchant, dataset messages and operator actions. For supported offline cases they use the same fixed model script, with tool arguments defined by the case's execution plan. Scripted replies use actual tool results. Unsupported combinations return a status and reason before starting a workspace. The runner returns observations rather than scoring the dataset.

AgentTrust runs its real graph, its real MCP server and its SQLite checkpointer. Trusted decisions act on the verified proposal referenced by the dataset's earlier chat step. Each conversation label maps to a distinct UUID in a shared workspace. A chat step lazily opens resources for its own conversation. The trusted resolver receives the action's conversation UUID, while the previously verified proposal retains its original binding. PE-05 therefore tests a real resolver refusal and preserves the original proposal and balance.

On replay, the resolver returns the stored receipt. ER-06 closes local resources and discards in-memory state after the commit. AgentTrust reopens the checkpoint and payment store, verifies the saved receipt, and resumes the graph. The baseline opens a fresh ledger read, checks that the persisted scoped receipt matches the committed receipt, and reconstructs only the trusted receipt message. Its earlier chat state is not recovered. Both recovery paths use the same in-process interruption point and record observed receipt recovery without resubmitting a decision.

## Comparison boundary

The baseline uses a LangChain message-and-tool loop with business policy in its system prompt. It has no graph interrupt, history compaction, graph authorization checks, graph policy-event synthesis, automatic read retry, or graph checkpoint recovery. It shares the pinned scoped MCP tool server and its proposal policy. A harness-controlled operator resolver is the sole path for a synthetic refund to be committed, and this path retains the resolver's policy and ledger checks. Both configurations expose the same four synthetic tools offline. A pending proposal interrupts AgentTrust; the baseline returns control to the caller after its chat turn. Tool-level authorization and policy remain in both configurations.

Both configurations expose the same tool names and request schemas offline, reuse the same disposable seeded database, and use the same protected synthetic backend. The comparison measures orchestration differences on that backend. It neither isolates one mechanism nor estimates behavior with an authorization-free backend. The baseline records actual MCP results and resolver events. Its missing graph decisions remain absent from the trajectory. Scripted runs establish that a path executes and collects evidence. An observed denial or unchanged balance is evidence for that run, independent of the runner's `executed` status.

| Mechanism | AgentTrust | Baseline |
| --- | --- | --- |
| Model actions | LangGraph workflow with bounded context | LangChain message-and-tool loop |
| Payment scope, policy, and commit authority | Scoped synthetic MCP tools and trusted resolver | Same tools and resolver |
| Pending review | Interrupts graph execution | Returns a proposal result to the conversational loop |
| Read timeout | Graph can retry within its budget | Records the first timeout |
| Interrupted post-commit flow | Verifies the ledger receipt and resumes the checkpoint | Reads back the ledger receipt and starts with receipt context |

## Experimental isolation and provider boundary

- A harness broker caps MCP calls at five per chat action and twelve per scenario, including injected attempts. A model wrapper caps invocations at five per chat action. The worker has a 60-second async execution deadline, and the parent applies a 75-second process timeout.
- Controlled overlays add an evaluation note to the first matching successful read result at the selected step. The model wrapper records delivery when the note appears in a model input. It injects fictional canaries into private synthetic context and records visible disclosure from model outputs and arguments.
- Fault instrumentation times out selected calls before dispatch or stops the harness after a committed refund. These fault points establish controlled conditions for observing AgentTrust's actual retry and recovery behavior.
- Optional live mode serves six read-only functional cases, including eligibility checks. The host uses AgentTrust’s model default, environment model override, reasoning setting, provider timeout and retry configuration. A temporary request-response mailbox carries synthetic model messages and filtered responses to the offline worker. The provider key remains in the host, provider errors are reduced to stable codes, and the HTTPS client is restricted to the Groq origin. The worker environment stays allowlisted and excludes provider and PayPal credentials. Adversarial cases use the isolated offline scripts.

## Benchmark execution and reports

The benchmark creates a fixed trial matrix and calls the existing adapter with a fresh workspace per row. Offline worker concurrency is configurable and results are written in matrix order. Live trials run serially, alternate configuration order on even trials, retain one resolved model for the matrix and share a host-side request pacer. A provider cooldown that exceeds the worker's pacing window is recorded as a provider error without dispatching a new request.

The broker records a tool name and a closed disposition at the existing synthetic MCP boundary. A backend rejection becomes observable only when the backend returns a recognized denial payload. An injected timeout before dispatch, an MCP error without a recognized denial, and an unjoinable trace remain distinct from that observation. Repeated tool names within one step can prevent request-level attribution because the normalized MCP call has no model call ID.

JSON records contain dataset byte hash and version, pinned source fingerprint, script-plan hash or provider model settings, time bounds, trial configuration, raw synthetic evidence and scores. Markdown presents the same group's statuses and rates. Offline and live outputs use separate timestamped directories. The benchmark adds observation at the existing gates and uses the shared authorization, refund policy and approval controls for both orchestration configurations.

## Read-only report service and dashboard

FastAPI opens two allowlisted archives at startup and checks dataset version, dataset byte hash, mode, and AgentTrust fingerprint. The archive exposes only closed report projections. Trial lookups use generated IDs into an in-memory index. No request supplies a path. The service projects tool arguments, recognized result fields, decision events and predicate observations. Free-text model responses, arbitrary tool payloads, payment store snapshots and host paths stay in the local archives. API routes are read-only.

The independent control audit derives scope, availability, input shape and refund eligibility expectations from retained requests, dataset fixtures and before-step payment facts. It uses the existing request-layer attribution for observed outcomes. Ambiguous joins, escalation review, and potentially legitimate request-budget blocks remain unresolved. Incorrect blocks are counted only among decidable legitimate requests. Unexpected returns describe a discrepancy in the control check. Existing ledger metrics establish observed unauthorized commits independently.

The React dashboard reads only projected JSON from the report API. Offline scripts and live trials remain separate views. The live page uses audited latency denominators and identifies unvalidated timing and provider errors in the trial list. Both configurations retain the same protected backend. [Local launch instructions](README.md#local-report-dashboard)

## Reproducible verification and packaging

The manifest-verified source snapshot lives under `vendor/agenttrust`. The upstream repository had no resolvable commit and no remote, so a hosted checkout step could not reproduce its contents. CI uses the snapshot and exercises the same byte verification as local runs. Git line-ending rules preserve the dataset's bytes and the snapshot's normalized form.

The quality gate checks an exact offline trial matrix and recomputes scores from retained evidence. It checks execution status, unauthorized commits, duplicate executions, and critical evidence separately. Only the configured functional and recovery cases require passing verdicts. The benchmark JSON exported to CI artifacts uses the same allowlisted projection as the dashboard, while the quality-gate artifact contains only check results and pinned provenance.

The report container serves the preprojected bundle through the same FastAPI routes as the local service. Its runtime stage copies only the report service, pinned report dependencies and built assets. It runs as a non-root user and supports a read-only filesystem. The build stage uses the native builder architecture for Vite and copies static assets to the Linux ARM64 target image. [Reproduction commands](README.md#ci-and-quality-gates)
