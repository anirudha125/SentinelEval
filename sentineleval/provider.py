"""Opt-in Groq broker. Provider access stays on the host side of the worker."""

import asyncio
import json
import os
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Event, Thread
from time import monotonic

from langchain_core.messages import AIMessage, message_to_dict, messages_from_dict

from .instrumentation import MAX_MODEL_TURNS

GROQ_BASE = "https://api.groq.com"
DEFAULT_MODEL = "openai/gpt-oss-20b"
TEMPERATURE = 0.7


def model_settings(name: str) -> dict:
    return {"model": name, "temperature": TEMPERATURE,
            "model_kwargs": {"include_reasoning": False} if name.startswith("openai/gpt-oss-") else {},
            "provider_timeout_seconds": 31, "provider_retries": 0, "max_tokens": None}


def publish(path: Path, data: dict):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(data), encoding="utf-8")
    pending.replace(path)


class WorkerModelClient:
    def __init__(self, workspace):
        self.workspace = workspace
        self.sequence = 0

    async def invoke(self, messages, tools):
        self.sequence += 1
        request = self.workspace / f"model-request-{self.sequence}.json"
        response = self.workspace / f"model-response-{self.sequence}.json"
        publish(request, {"messages": [message_to_dict(message) for message in messages], "tools": tools})
        async with asyncio.timeout(30):
            while not response.exists():
                await asyncio.sleep(0.05)
            data = json.loads(response.read_text(encoding="utf-8"))
        if data.get("error"):
            raise RuntimeError("The provider request failed.")
        return AIMessage.model_validate(data["message"])


def provider_reply(model, key, request):
    from langsmith import tracing_context

    with tracing_context(enabled=False):
        reply = model.bind_tools(request["tools"]).invoke(messages_from_dict(request["messages"]))
    record = {"content": reply.text, "tool_calls": reply.tool_calls, "usage_metadata": reply.usage_metadata}
    payload = json.dumps(record)
    if key in payload or re.search(r"gsk_[A-Za-z0-9_-]+", payload):
        raise ValueError("Provider output contained a credential-like value.")
    return {"message": record}


def model_factory(key, client, name=None):
    from groq import Groq
    from langchain_groq import ChatGroq

    if os.environ.get("GROQ_CUSTOM_HEADERS"):
        raise ValueError("Custom provider headers are disabled for evaluation.")
    name = name or os.environ.get("GROQ_MODEL", "").strip() or DEFAULT_MODEL
    client = Groq(api_key=key, base_url=GROQ_BASE, timeout=31, max_retries=0, http_client=client)
    options = model_settings(name)["model_kwargs"]
    return ChatGroq(model=name, api_key=key, base_url=GROQ_BASE, max_retries=0, timeout=31,
                    temperature=TEMPERATURE, model_kwargs=options, client=client.chat.completions, async_client=object())


def groq_destination(request):
    url = request.url
    if (url.scheme != "https" or url.host != "api.groq.com" or url.port not in (None, 443)
            or url.path != "/openai/v1/chat/completions" or request.method != "POST"):
        raise PermissionError("Provider destination is outside the allowlist.")


class ProviderPacer:
    """Shared sequential benchmark cooldown, measured per provider request."""

    def __init__(self, spacing: float):
        self.spacing = spacing
        self.next_at = 0.0

    def acquire(self, stop: Event) -> bool:
        delay = max(0.0, self.next_at - monotonic())
        if delay >= 20 or stop.wait(delay):
            return False
        self.next_at = monotonic() + self.spacing
        return True

    def rate_limited(self, retry_after):
        try:
            seconds = float(retry_after)
            if not 0 <= seconds < float("inf"):
                raise ValueError
        except (ValueError, TypeError):
            try:
                seconds = (parsedate_to_datetime(retry_after) - datetime.now(UTC)).total_seconds()
            except (ValueError, TypeError):
                seconds = 60
        self.next_at = max(self.next_at, monotonic() + seconds)


class ProviderBroker:
    def __init__(self, workspace: Path, key: str, *, pacer=None, model_name=None):
        self.workspace = workspace
        self.key = key
        self.pacer = pacer
        self.model_name = model_name
        self.errors: list[str] = []
        self.stop = Event()
        self.thread = Thread(target=self.serve, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exception):
        self.stop.set()
        self.thread.join(timeout=1)

    def serve(self):
        import httpx

        with httpx.Client(trust_env=False, follow_redirects=False,
                          event_hooks={"request": [groq_destination]}) as client:
            model = None
            for index in range(1, MAX_MODEL_TURNS + 1):
                request = self.workspace / f"model-request-{index}.json"
                while not request.exists():
                    if self.stop.wait(0.05):
                        return
                try:
                    if self.pacer is not None and not self.pacer.acquire(self.stop):
                        response = {"error": "provider_cooldown"}
                    else:
                        if model is None:
                            model = (model_factory(self.key, client, self.model_name) if self.model_name
                                     else model_factory(self.key, client))
                        response = provider_reply(model, self.key, json.loads(request.read_text(encoding="utf-8")))
                except Exception as error:
                    status = getattr(error, "status_code", None)
                    code = {429: "provider_rate_limit", 401: "provider_authentication", 403: "provider_access_denied"}.get(
                        status, "provider_request_failed"
                    )
                    if status == 429 and self.pacer is not None:
                        self.pacer.rate_limited(error.response.headers.get("retry-after"))
                    response = {"error": code}
                if "error" in response:
                    self.errors.append(response["error"])
                if self.stop.is_set():
                    return
                try:
                    publish(self.workspace / f"model-response-{index}.json", response)
                except OSError:
                    return
