"""Verify and stage only the reviewed AgentTrust modules."""

import hashlib
import json
from pathlib import Path

DEFAULT_AGENTTRUST_SOURCE = Path(__file__).resolve().parent.parent / "vendor" / "agenttrust"


class SourceError(RuntimeError):
    """The local AgentTrust source does not match the reference."""


def source_manifest() -> dict[str, str]:
    return json.loads(Path(__file__).with_name("agenttrust-source.json").read_text(encoding="utf-8"))["files"]


def manifest_fingerprint(files: dict[str, str]) -> str:
    payload = json.dumps(files, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class AgentTrustSource:
    def __init__(self, root: Path):
        manifest = source_manifest()
        self._modules: dict[str, bytes] = {}
        for name, expected in manifest.items():
            try:
                content = (root / name).read_bytes().replace(b"\r\n", b"\n")
            except OSError:
                raise SourceError(f"Cannot read AgentTrust source file {name}.") from None
            if hashlib.sha256(content).hexdigest() != expected:
                raise SourceError(f"AgentTrust source differs from the reference for {name}.")
            self._modules[name] = content
        self.fingerprint = manifest_fingerprint(manifest)

    def stage(self, workspace: Path, *, names=None) -> None:
        for name in self._modules if names is None else names:
            (workspace / name).write_bytes(self._modules[name])
