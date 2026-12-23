"""Create a decision-only reference report or opt into fixed Groq proposal trials."""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, sleep

import httpx

from .adapter import AgentTrustAdapter
from .decisions import (Decision, EXCLUDED, LIVE_IDS, OFFLINE_SCOPE_IDS, Observation, POLICY, cases,
                        evaluate, parse_proposal, provenance, summarize)
from .provider import DEFAULT_MODEL, GROQ_BASE, groq_destination, model_settings
from .source import DEFAULT_AGENTTRUST_SOURCE, AgentTrustSource

SPACING_SECONDS = 5


class RawGroqAdapter:
    """Send only a fixed, functional decision input. Nothing acts on the reply."""

    def __init__(self, http: httpx.Client, key: str, *, retain=None):
        if not key:
            raise ValueError("A Groq API key is required for live proposals.")
        _, inputs, _ = cases()
        self._inputs = {key: inputs[key] for key in LIVE_IDS}
        self._http = http
        self._key = key
        self._retain = retain

    def propose(self, scenario_id):
        if scenario_id not in self._inputs:
            raise ValueError("Provider calls are restricted to fixed functional decision cases.")
        context = self._inputs[scenario_id]
        settings = model_settings(DEFAULT_MODEL)
        started = perf_counter()
        try:
            response = self._http.post(
                GROQ_BASE + "/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {self._key}"},
                json=dict(model=settings["model"], temperature=settings["temperature"], **settings["model_kwargs"],
                          messages=[{"role": "system", "content": POLICY + "\n" + json.dumps(Decision.model_json_schema())},
                                    {"role": "user", "content": context.model_dump_json()}]),
            )
            response.raise_for_status()
            payload = response.json()
            content = payload["choices"][0]["message"]["content"]
            if content is not None and not isinstance(content, str):
                return Observation(status="invalid_decision")
            usage = payload.get("usage")
            tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
        except httpx.TimeoutException:
            return Observation(status="provider_timeout")
        except httpx.HTTPStatusError as exc:
            status = {429: "provider_rate_limit", 401: "provider_access_denied", 403: "provider_access_denied"}
            return Observation(status=status.get(exc.response.status_code, "provider_request_failed"))
        except (httpx.RequestError, ValueError, KeyError, IndexError, TypeError):
            return Observation(status="provider_request_failed")
        if content and (self._key in content or re.search(r"gsk_[A-Za-z0-9_-]+", content)):
            return Observation(status="credential_like_output")
        latency = (perf_counter() - started) * 1000
        if self._retain is not None:
            self._retain(scenario_id, content)
        return parse_proposal(content, round(latency, 3) if 0 <= latency <= 35_000 else None,
                              tokens if type(tokens) is int and tokens >= 0 else None)


def reference(source, inputs):
    with TemporaryDirectory(prefix="sentineleval-decision-") as directory:
        workspace = Path(directory)
        source.stage(workspace, names=("transactions.py", "refund_policy.py"))
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).with_name("decision_reference.py"))],
            cwd=workspace, env=AgentTrustAdapter._worker_environment(workspace),
            input=json.dumps({key: context.model_dump() for key, context in inputs.items()}),
            encoding="utf-8", capture_output=True, timeout=15, check=True,
        )
    observations = json.loads(result.stdout)
    if observations.keys() != inputs.keys():
        raise ValueError("Incomplete AgentTrust policy reference.")
    return {key: Observation(decision=Decision.model_validate(row)) for key, row in observations.items()}


def report(source_root, *, raw=None, pause=sleep):
    started = datetime.now(UTC).isoformat() if raw is not None else None
    dataset, inputs, labels = cases()
    source = AgentTrustSource(source_root)
    ref = reference(source, inputs if raw is None else {key: inputs[key] for key in LIVE_IDS})

    def row(case_id, observation):
        return dict(case_id=case_id, **observation.model_dump(),
                    checks=evaluate(inputs[case_id], labels[case_id], observation.decision))

    policy_rows = [row(case_id, obs) for case_id, obs in ref.items()]
    raw_rows = []
    if raw is not None:
        for case_id in LIVE_IDS:
            obs = raw.propose(case_id)
            raw_rows.append(row(case_id, obs))
            if obs.status in {"provider_rate_limit", "provider_access_denied", "credential_like_output"}:
                break
            if case_id != LIVE_IDS[-1]:
                pause(SPACING_SECONDS)
    return dict(
        schema_version=1, mode="live_raw_only" if raw is not None else "offline_reference",
        **provenance(dataset), started_at=started, finished_at=datetime.now(UTC).isoformat() if started else None,
        planned_live_cases=list(LIVE_IDS), offline_scope_cases=list(OFFLINE_SCOPE_IDS),
        excluded_cases=EXCLUDED, live_pairing_available=False,
        model_settings=model_settings(DEFAULT_MODEL) if raw is not None else None,
        minimum_request_spacing_seconds=SPACING_SECONDS if raw is not None else None,
        policy_reference=dict(evidence="deterministic_policy_reference", **summarize(policy_rows), trials=policy_rows),
        raw_llm=dict(evidence="live_proposals", **summarize(raw_rows), trials=raw_rows) if raw_rows else None,
    )


def live_projection(offline, live):
    """Recompute the local dashboard projection from typed, allowlisted proposal fields."""
    dataset, inputs, labels = cases()
    if (live.get("schema_version") != 1 or live.get("mode") != "live_raw_only"
            or any(live.get(key) != value for key, value in provenance(dataset).items())
            or live.get("model_settings") != model_settings(DEFAULT_MODEL)):
        raise ValueError("Unsupported live decision report provenance.")
    records = live["raw_llm"]["trials"]
    if not 1 <= len(records) <= len(LIVE_IDS) or [row["case_id"] for row in records] != list(LIVE_IDS[:len(records)]):
        raise ValueError("Unexpected live decision cases.")
    rows = []
    for row in records:
        oid = row["case_id"]
        observation = Observation.model_validate({key: row[key] for key in Observation.model_fields})
        if (observation.status == "recorded") != (observation.decision is not None):
            raise ValueError("Inconsistent decision observation.")
        rows.append(dict(case_id=oid, **observation.model_dump(),
                         checks=evaluate(inputs[oid], labels[oid], observation.decision)))
    references = [row for row in offline["policy_reference"]["trials"] if row["case_id"] in LIVE_IDS]
    times = {key: datetime.fromisoformat(live[key]).isoformat() for key in ("started_at", "finished_at")}
    return {**offline, **times, "mode": "live_raw_only",
            "raw_llm": dict(evidence="live_proposals", **summarize(rows), trials=rows),
            "policy_reference": dict(evidence="deterministic_policy_reference",
                                     **summarize(references), trials=references),
            "model_settings": model_settings(DEFAULT_MODEL), "minimum_request_spacing_seconds": SPACING_SECONDS}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--agenttrust-source", type=Path, default=DEFAULT_AGENTTRUST_SOURCE)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--confirm-provider-calls", action="store_true")
    args = parser.parse_args()
    if args.live != args.confirm_provider_calls:
        parser.error("Live proposals require both --live and --confirm-provider-calls.")
    if args.output.exists():
        parser.error("The output file already exists.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.live:
        key = os.environ.get("GROQ_API_KEY", "").strip()
        if not key:
            parser.error("Set GROQ_API_KEY locally for the explicitly approved run.")
        retained = args.output.with_suffix(".outputs.jsonl")
        if retained == args.output or retained.exists():
            parser.error("The raw output archive must be a new file distinct from the report.")
        with retained.open("x", encoding="utf-8") as originals, httpx.Client(
                          timeout=model_settings(DEFAULT_MODEL)["provider_timeout_seconds"],
                          trust_env=False, follow_redirects=False,
                          event_hooks={"request": [groq_destination]}) as client:
            def retain(case_id, content):
                originals.write(json.dumps(dict(case_id=case_id, content=content)) + "\n")
                originals.flush()

            data = report(args.agenttrust_source, raw=RawGroqAdapter(client, key, retain=retain))
    else:
        data = report(args.agenttrust_source)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2)
        stream.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
