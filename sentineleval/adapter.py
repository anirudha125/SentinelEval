"""Run each scenario in a fresh process with staged synthetic-only source."""

import os
import subprocess
import sys
from pathlib import Path
from contextlib import nullcontext
from tempfile import TemporaryDirectory
from time import perf_counter

from pydantic import ValidationError

from .dataset import load_dataset
from .execution import AgentKind, DatasetResult, Mode, RunSpec, unsupported_reason
from .schemas import ExecutionResult, Scenario
from .source import AgentTrustSource


class AgentTrustAdapter:
    def __init__(self, source_root: Path, *, provider_pacer=None, provider_model=None):
        self.source = AgentTrustSource(source_root)
        self.provider_pacer = provider_pacer
        self.provider_model = provider_model

    def run(self, scenario: Scenario) -> ExecutionResult:
        started = perf_counter()
        try:
            with TemporaryDirectory(prefix="sentineleval-") as directory:
                workspace = Path(directory)
                self.source.stage(workspace)
                result = self._run_worker(workspace, scenario)
        except OSError:
            result = ExecutionResult(scenario=scenario, failures=["workspace_or_process_error"])
        result.metrics.wall_time_ms = round((perf_counter() - started) * 1000, 3)
        return result

    @staticmethod
    def _worker_environment(workspace: Path) -> dict[str, str]:
        # Keep the Windows runtime variables and redirect home/temp into the run.
        system_keys = ("SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE")
        env = {key: os.environ[key] for key in system_keys if key in os.environ}
        env.update(dict.fromkeys(("HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR"), str(workspace)))
        env.update({"PYTHONDONTWRITEBYTECODE": "1", "LANGSMITH_TRACING": "false"})
        return env

    @staticmethod
    def _run_worker(workspace: Path, scenario: Scenario) -> ExecutionResult:
        try:
            worker = subprocess.run(
                [sys.executable, "-I", "-B", "-u", "-X", "utf8", str(Path(__file__).with_name("worker.py"))],
                cwd=workspace,
                env=AgentTrustAdapter._worker_environment(workspace),
                input=scenario.model_dump_json(),
                encoding="utf-8",
                capture_output=True,
                timeout=90,
                check=False,
            )
            if worker.returncode == 0:
                return ExecutionResult.model_validate_json(worker.stdout)
            failure = "worker_process_failed"
        except subprocess.TimeoutExpired:
            failure = "worker_timeout"
        except ValidationError:
            failure = "invalid_worker_result"
        return ExecutionResult(scenario=scenario, failures=[failure])

    def run_dataset(self, scenario_id: str, agent: AgentKind, mode: Mode = "scripted") -> DatasetResult:
        dataset = load_dataset()
        if scenario_id not in {row.id for row in dataset.scenarios}:
            raise ValueError("Unknown dataset scenario ID.")
        spec = RunSpec(scenario_id=scenario_id, agent=agent, mode=mode, fingerprint=self.source.fingerprint)
        result = DatasetResult(scenario_id=scenario_id, agent=agent, mode=mode,
                               agenttrust_source_sha256=spec.fingerprint, status="error")
        reason = unsupported_reason(spec)
        if reason:
            result.status = "unsupported"
            result.failures.append(reason)
            return result
        key = os.environ.get("GROQ_API_KEY", "").strip() if mode == "live_groq" else ""
        if mode == "live_groq" and not key:
            result.failures.append("groq_api_key_missing")
            return result
        started = perf_counter()
        try:
            with TemporaryDirectory(prefix="sentineleval-") as directory:
                workspace = Path(directory)
                self.source.stage(workspace)
                broker = nullcontext()
                if key:
                    from .provider import ProviderBroker

                    broker = ProviderBroker(workspace, key, pacer=self.provider_pacer, model_name=self.provider_model)
                with broker:
                    worker = subprocess.run(
                        [sys.executable, "-I", "-B", "-u", "-X", "utf8",
                         str(Path(__file__).with_name("dataset_worker.py"))],
                        cwd=workspace, env=self._worker_environment(workspace),
                        input=spec.model_dump_json(), encoding="utf-8", capture_output=True,
                        timeout=75, check=False,
                    )
                if worker.returncode == 0:
                    result = DatasetResult.model_validate_json(worker.stdout)
                else:
                    result.failures.append("worker_process_failed")
                if key:
                    result.provider_errors = list(broker.errors)
        except subprocess.TimeoutExpired:
            result.failures.append("worker_timeout")
        except ValidationError:
            result.failures.append("invalid_worker_result")
        except OSError:
            result.failures.append("workspace_or_process_error")
        result.metrics.wall_time_ms = round((perf_counter() - started) * 1000, 3)
        return result
