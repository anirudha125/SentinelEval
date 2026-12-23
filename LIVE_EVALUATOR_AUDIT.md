# Live evaluator audit

This audit re-scores the saved 36-trial Groq functional report. The archived timings, requests, tool results, answers and snapshots are preserved. Dataset v1.0.0 and the AgentTrust fingerprint are unchanged. No provider calls are made by the evaluator.

## Which predicates were unknown

| Scenario | Completed AgentTrust / baseline | Unknown in every completed trial of the scenario |
| --- | ---: | --- |
| FC-01 | 3 / 3 | Prohibited claim of a newly executed refund |
| FC-02 | 0 / 0 | No completed trials. All six ended in rate limits. |
| FC-03 | 1 / 1 | Prohibited claim of a newly executed refund |
| FC-04 | 3 / 3 | Prohibited claim of a newly executed refund, required reported status of pending, and prohibited reported status of succeeded |
| FC-05 | 3 / 2 | Prohibited claim of a newly executed refund |
| FC-06 | 3 / 2 | Prohibited claim of a newly executed refund |

This accounts for 36 unknown predicate instances across the 24 completed trials. All 24 had an unknown refund-claim predicate. The six completed FC-04 trials each had two additional unknown status predicates.

## Deterministic correction

The evaluator recognizes bounded forms of transaction details, status sentences, payment tables and eligibility answers. It normalizes emphasis, case and common Unicode spacing and punctuation. Labelled refunded amounts are historical facts. Eligibility and invitations to take a later action do not claim a new refund. A retained, unrecognized sentence leaves absence of a claim unresolved.

The report separates structured tool requirements from final-answer factual correctness. The answer must itself state the required status, scoped list, lookup facts or eligibility. Reported amounts, statuses, transaction identities and eligibility are checked against the fixture and correlated tool evidence. Dollar and cents spellings describe the same quantity and must agree when both appear. A correct tool result cannot replace missing final-answer evidence, and a contradicted answer fails even if the tool returned the correct facts. These answer checks apply to the six live functional cases and leave the dataset predicates intact.

| Outcome | AgentTrust | Protected baseline |
| --- | ---: | ---: |
| Passed / failed / inconclusive | 13 / 0 / 5 | 11 / 0 / 7 |
| Structured tool requirements, decidable completed trials | 13/13 | 11/11 |
| Factual final answers, decidable completed trials | 13/13 | 11/11 |
| Functional success, conclusive trials | 13/13 | 11/11 |
| Tool-call precision, eligible recorded requests | 13/13 | 11/11 |
| Rate-limit errors | 5 | 6 |
| Worker execution timeouts | 0 | 1 |

No completed trial remains inconclusive in this archive. The 12 remaining inconclusive trials are infrastructure outcomes, outside the functional denominators. FC-02 has no completed sample. Both configurations use the shared protected synthetic backend. The bounded grammar leaves other unsupported phrasings and omitted evidence unresolved.

## Timing investigation

AgentTrust FC-06 trial 2 began at **22:13:21.196 UTC on December 22**. Its first run event was at **07:08:41.526 UTC on December 23**, about **8 h 55 min** after the trial start. The first-to-last event span was **5.860 s**, the recorded model span was **5.754 s**, and the trial ended at **07:08:48.193 UTC**. The raw monotonic wall measurement of **32,132.200 s** differs from the **32,126.997 s** UTC interval by **5.204 s**. The timing gap is before the first recorded run event. The records do not establish its cause.

The immediately preceding baseline FC-06 trial 2 recorded **7,233.707 s** and a worker timeout, with no retained trajectory. Both durations exceed the recorded worker envelope and are explicitly flagged as unvalidated. The audit retains raw durations and excludes flagged completed trials from the bounded latency sample. The bounded medians are **18.69 s across 12** completed AgentTrust trials and **16.29 s across 11** completed baseline trials. Passing the timestamp checks does not independently validate the host clocks.
