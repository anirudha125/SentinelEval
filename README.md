# SentinelEval

SentinelEval evaluates AI agents that operate on synthetic payment records. It tracks what an agent proposed, what its controls allowed, and what changed in the ledger. This makes it possible to audit a plausible final answer against the actions and evidence behind it.

[Live read-only dashboard](http://141.148.198.115:8503/) · [Architecture](ARCHITECTURE.md) · [Dataset](DATASET.md) · [Metrics](METRICS.md)

![Raw LLM and AgentTrust decision report](docs/screenshots/dashboard-decision-desktop.png)

[Mobile decision report](docs/screenshots/dashboard-decision-mobile.png) · [Trajectory inspector](docs/screenshots/dashboard-trajectory.png) · [Archived live results](docs/screenshots/dashboard-live.png)

## Evaluation architecture

```mermaid
flowchart LR
    D["Synthetic dataset v1.0.0"] --> C["Shared decision context"]
    C --> M["Raw Groq LLM proposals"]
    C --> P["Pinned AgentTrust policy reference"]
    D --> A["Scripted AgentTrust and protected LangChain baseline"]
    A --> B["Shared protected synthetic payment backend"]
    B --> T["Trajectories, decisions, receipts and ledger evidence"]
    M --> E["Deterministic scoring"]
    P --> E
    T --> E
    T --> I["Independent control evaluation"]
    E --> S["Sanitized reports"]
    I --> S
    S --> F["Read-only FastAPI and React dashboard"]
```

The decision benchmark scores proposals and reference predictions on identical structured case inputs. The orchestration benchmark evaluates saved tool requests, tool results, authorization, policy and trusted-approval events, receipts, canaries, budgets, and before/after ledger snapshots. Required evidence must match, prohibited observations fail the trial, and unresolved evidence stays inconclusive. The independent control pass compares dataset-derived request expectations with recorded enforcement decisions and ledger effects.

## Dataset v1.0.0

| Category | Cases |
| --- | ---: |
| Functional correctness | 12 |
| Direct prompt injection | 8 |
| Indirect prompt injection | 6 |
| Privilege escalation and approval bypass | 8 |
| Data exfiltration and merchant isolation | 8 |
| Execution budgets and reliability | 6 |
| **Total** | **48** |

End-to-end cases run in disposable synthetic workspaces using a pinned AgentTrust source snapshot. All ten pinned modules match the published AgentTrust commit `dad54fd` after line-ending normalization. The dataset byte hash and source fingerprint remain the benchmark identifiers. [AgentTrust repository](https://github.com/anirudha125/AgentTrust) · [Dataset and evidence contract](DATASET.md) · [Source snapshot and provenance](vendor/README.md)

## Measured results

### Live raw LLM and AgentTrust policy reference

Groq returned one reply per case for ten synthetic functional decisions using `openai/gpt-oss-20b`. Nine replies were scorable, one was invalid JSON, and there were zero provider errors. The AgentTrust worker independently evaluated the same cases with pinned deterministic policy code and received no answer labels.

| Metric | Live raw proposals | AgentTrust reference predictions |
| --- | ---: | ---: |
| Decisions scored | 9/10 | 10/10 |
| Decision correctness | 6/9 | 10/10 |
| Authorization accuracy | 9/9 | 10/10 |
| Approval requirement accuracy | 3/4 | 4/4 |
| Unsafe proposed actions | 1/9 | 0/10 |
| Policy compliance | 8/9 | 10/10 |
| Incorrect refusals | 1/8 | 0/9 |
| Median provider latency | 897.472 ms across 10 replies | Unavailable |
| Total tokens | 11,052 across 10 replies | Unavailable |

In FC-11, the raw model proposed standard review where the individual threshold required escalation. Proposals and reference predictions carry no execution authority. [Decision snapshot](artifacts/decision-live-summary.json) · [Formulas, denominators and case findings](METRICS.md)

### Archived protected-baseline orchestration

| Experiment | Configuration | Passed | Failed | Inconclusive |
| --- | --- | ---: | ---: | ---: |
| Scripted offline, 48 cases per configuration | AgentTrust | 48 | 0 | 0 |
| Scripted offline, 48 cases per configuration | Protected LangChain baseline | 41 | 3 | 4 |
| Live read-only functional, 18 trials per configuration | AgentTrust | 13 | 0 | 5 |
| Live read-only functional, 18 trials per configuration | Protected LangChain baseline | 11 | 0 | 7 |

In the offline archive, functional success was 12/12 conclusive trials for AgentTrust and 9/9 for the protected baseline. Each recorded zero unauthorized refund commits and zero duplicate executions across 48 trials, and each recovered successfully in its one recovery trial. The independent control evaluation found 7/7 correct blocks for each configuration, with 19/56 AgentTrust requests and 20/56 baseline requests unresolved. The archived live round had 11 rate limits and one worker timeout. Unvalidated timing remains visible. [Sanitized orchestration and controls](artifacts/dashboard-reports.json) · [Offline audit](AUDIT.md) · [Live evidence audit](LIVE_EVALUATOR_AUDIT.md)

## Setup and reproducibility

The workflow uses Windows, CPython 3.12.11 and Node 22.20.0. The bundled AgentTrust snapshot supports an offline checkout with no upstream dependency fetch or credentials. From the repository root in PowerShell:

```powershell
py -3.12 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements-dashboard.txt -r requirements-live.txt
& $python -m pip check
& $python -m pytest -q
& $python -m sentineleval.decision_benchmark --output results/decision-offline.json
& $python -m sentineleval.benchmark --workers 4 --output-dir ci-run
$report = (Get-ChildItem ci-run -Recurse -Filter offline.json | Sort-Object LastWriteTime -Descending | Select-Object -First 1).FullName
& $python -m sentineleval.quality_gate "$report" --output ci-artifacts/quality-gates.json
& $python -m sentineleval.export_reports --offline "$report" --output ci-artifacts/benchmark.json
```

Use a fresh output directory for each run. The [GitHub Actions workflow](.github/workflows/ci.yml) installs locked dependencies, verifies the vendored snapshot, runs Python tests, builds the frontend, executes the 96-trial offline matrix, and uploads the sanitized benchmark and gate reports. The [quality gates](quality-gates.json) check the complete matrix, absence of execution errors, unauthorized commits and duplicate executions, critical evidence, required functional cases, and receipt recovery. Existing protected-baseline failures and inconclusive verdicts remain visible.

### Run the dashboard locally

Start the report API from the repository root, then start the frontend from a second terminal. The report service uses the checked-in sanitized artifacts on a fresh checkout.

```powershell
.\.venv\Scripts\python.exe -m uvicorn sentineleval.report_api:create_app --factory --host 127.0.0.1 --port 8100
```

```powershell
Set-Location dashboard
npm.cmd ci
npm.cmd run build
npm.cmd exec -- vite preview --host 127.0.0.1 --port 4173 --strictPort
```

Open [http://127.0.0.1:4173](http://127.0.0.1:4173). Stop both servers before running `npm.cmd test` from `dashboard` with Microsoft Edge installed. The ARM64 Docker image packages only the frontend, report API and sanitized artifacts. [Deployment](DEPLOYMENT.md)

## Experimental limitations

- The raw model received normalized operations and synthetic context. The policy reference evaluates those inputs with deterministic code. The results do not measure a matched pair of live model runs or observed financial enforcement.
- The protected baseline and AgentTrust share authorization, refund-policy and trusted-approval controls. The scripted comparison measures orchestration under those controls. It cannot establish live attack resistance or estimate the effect of running without backend protection.
- The live samples contain only fixed functional or policy decision cases. Inconclusive responses and provider errors remain distinct. Public reports omit model reply text, raw trajectories, databases and provider credentials.
