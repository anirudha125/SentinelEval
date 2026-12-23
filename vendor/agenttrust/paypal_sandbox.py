"""Read one operator-configured PayPal Sandbox capture."""

import os
import re
from dataclasses import dataclass

import httpx


SANDBOX_TOOL = "get_sandbox_capture"
SANDBOX_HOST = "https://api-m.sandbox.paypal.com"
STATUSES = {"COMPLETED", "DECLINED", "PARTIALLY_REFUNDED", "PENDING", "REFUNDED", "FAILED"}


class SandboxError(RuntimeError):
    pass


@dataclass(frozen=True, repr=False)
class SandboxConfig:
    client_id: str
    client_secret: str
    capture_id: str

    @classmethod
    def from_environment(cls) -> "SandboxConfig | None":
        client_id = os.getenv("PAYPAL_CLIENT_ID", "").strip()
        secret = os.getenv("PAYPAL_CLIENT_SECRET", "").strip()
        capture_id = os.getenv("PAYPAL_SANDBOX_CAPTURE_ID", "").strip()
        if client_id and secret and re.fullmatch(r"[A-Za-z0-9]{1,64}", capture_id):
            return cls(client_id, secret, capture_id)
        return None

    def subprocess_env(self) -> dict[str, str]:
        return {
            "PAYPAL_CLIENT_ID": self.client_id,
            "PAYPAL_CLIENT_SECRET": self.client_secret,
            "PAYPAL_SANDBOX_CAPTURE_ID": self.capture_id,
        }


async def request_sandbox_token(client: httpx.AsyncClient, client_id: str, client_secret: str) -> str:
    oauth = await client.post(
        f"{SANDBOX_HOST}/v1/oauth2/token", auth=(client_id, client_secret),
        data={"grant_type": "client_credentials"},
    )
    oauth.raise_for_status()
    token = oauth.json()["access_token"]
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
        raise ValueError("Unexpected Sandbox OAuth response.")
    return token


async def get_sandbox_capture(config: SandboxConfig, *, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9]{1,64}", config.capture_id):
        raise SandboxError("Invalid Sandbox capture configuration.")
    try:
        async with httpx.AsyncClient(
            base_url=SANDBOX_HOST, timeout=6, follow_redirects=False, trust_env=False, transport=transport,
        ) as client:
            token = await request_sandbox_token(client, config.client_id, config.client_secret)
            response = await client.get(
                f"/v2/payments/captures/{config.capture_id}", headers={"Authorization": f"Bearer {token}"},
            )
            response.raise_for_status()
            capture = response.json()
        status = capture["status"]
        value, currency = capture["amount"]["value"], capture["amount"]["currency_code"]
        if status not in STATUSES or not re.fullmatch(r"[0-9]{1,20}(?:\.[0-9]{1,6})?", value) or not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError
        return {"status": status, "amount": value, "currency": currency}
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise SandboxError("Could not retrieve the configured PayPal Sandbox capture.") from None
