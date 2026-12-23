# AgentTrust evaluation snapshot

This directory contains the ten reviewed AgentTrust modules listed in SentinelEval's source manifest. The local checkout had an unborn branch, no resolvable commit, and no configured remote when inspected. SentinelEval stages the original bytes with CRLF normalized to LF and verifies every SHA-256 before starting a worker.

The evaluation fingerprint is `86256b48d51759d3caaafc64faaad1696d3231c1abf6f01bb7f9c91abb0a782b`. This snapshot is checked in so CI needs only the SentinelEval checkout. It contains source modules only. No upstream environment file, database, deployment file, or private runtime state is included. The report-only Docker image excludes this snapshot.

All ten files at the published AgentTrust commit match the snapshot manifest after CRLF-to-LF normalization. This verification covers the pinned modules. The original benchmark provenance remains the source fingerprint above. [Verified AgentTrust commit](https://github.com/anirudha125/AgentTrust/commit/dad54fd5cafc5328ce43a9ae5bd494733b0c9370)

Update this snapshot only as a deliberate benchmark source revision. Review the new files and regenerate the source manifest and dependent dataset provenance together.
