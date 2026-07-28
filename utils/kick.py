import base64
import binascii
import threading
import time
from datetime import datetime, timezone
from typing import Any

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from utils.helpers import log
from utils.secrets import KICK_CLIENT_ID, KICK_CLIENT_SECRET

TOKEN_URL         = "https://id.kick.com/oauth/token"
API_BASE          = "https://api.kick.com/public/v1"
CHANNELS_URL      = f"{API_BASE}/channels"
PUBLIC_KEY_URL    = f"{API_BASE}/public-key"
SUBSCRIPTIONS_URL = f"{API_BASE}/events/subscriptions"

HTTP_TIMEOUT  = 15
TOKEN_LEEWAY  = 60
DEFAULT_EXPIRY = 3600
TIMESTAMP_TOLERANCE = 300
KEY_REFRESH_COOLDOWN = 300
KEY_FETCH_COOLDOWN = 60

LIVESTREAM_EVENT   = "livestream.status.updated"
LIVESTREAM_VERSION = 1
WEBHOOK_METHOD     = "webhook"

HEADER_MESSAGE_ID = "Kick-Event-Message-Id"
HEADER_TIMESTAMP  = "Kick-Event-Message-Timestamp"
HEADER_SIGNATURE  = "Kick-Event-Signature"
HEADER_EVENT_TYPE = "Kick-Event-Type"

_token: dict[str, Any] = {"value": None, "expires": 0.0}
_public_key: rsa.RSAPublicKey | None = None
_token_lock = threading.Lock()
_key_lock = threading.Lock()
_key_refreshed_at = 0.0
_key_attempted_at = 0.0


def configured() -> bool:
    return bool(KICK_CLIENT_ID and KICK_CLIENT_SECRET)


def reset_token() -> None:
    with _token_lock:
        _token["value"] = None
        _token["expires"] = 0.0


def app_token() -> str | None:
    with _token_lock:
        if _token["value"] and time.time() < _token["expires"] - TOKEN_LEEWAY:
            return _token["value"]
    if not configured():
        return None
    try:
        response = requests.post(
            TOKEN_URL,
            data={
                "grant_type": "client_credentials",
                "client_id": KICK_CLIENT_ID,
                "client_secret": KICK_CLIENT_SECRET,
            },
            timeout=HTTP_TIMEOUT,
        )
        if response.status_code != 200:
            log.error(f"Kick token HTTP {response.status_code}")
            return None
        data  = response.json()
        token = data.get("access_token")
        if not token:
            log.error("Kick token missing from response")
            return None
        with _token_lock:
            _token["value"]   = token
            _token["expires"] = time.time() + int(data.get("expires_in", DEFAULT_EXPIRY))
        return token
    except Exception as error:
        log.error(f"Kick token error: {error}")
        return None


def _authorised_request(method: str, url: str, **kwargs) -> Any:
    token = app_token()
    if not token:
        return None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    try:
        response = requests.request(
            method, url, headers=headers, timeout=HTTP_TIMEOUT, **kwargs
        )
        if response.status_code == 401:
            reset_token()
            log.error(f"Kick API unauthorized: {url}")
            return None
        if response.status_code >= 400:
            log.error(f"Kick API HTTP {response.status_code} for {url}: {response.text[:200]}")
            return None
        return response.json() if response.content else {}
    except Exception as error:
        log.error(f"Kick API error for {url}: {error}")
        return None


def fetch_channel(slug: str) -> dict | None:
    payload = _authorised_request("GET", CHANNELS_URL, params={"slug": slug})
    if not payload:
        return None
    items = payload.get("data") or []
    return items[0] if items else None


def broadcaster_id(slug: str) -> int | None:
    channel = fetch_channel(slug)
    if not channel:
        return None
    return channel.get("broadcaster_user_id")


def list_subscriptions() -> list[dict]:
    payload = _authorised_request("GET", SUBSCRIPTIONS_URL)
    if not payload:
        return []
    return payload.get("data") or []


def subscribe(user_id: int, event: str = LIVESTREAM_EVENT, version: int = LIVESTREAM_VERSION) -> bool:
    payload = _authorised_request(
        "POST",
        SUBSCRIPTIONS_URL,
        json={
            "broadcaster_user_id": user_id,
            "events": [{"name": event, "version": version}],
            "method": WEBHOOK_METHOD,
        },
    )
    if payload is None:
        return False
    created = payload.get("data") or []
    for entry in created:
        if entry.get("error"):
            log.error(f"Kick subscription rejected: {entry}")
            return False
    return True


def unsubscribe(subscription_id: str) -> bool:
    return _authorised_request(
        "DELETE", SUBSCRIPTIONS_URL, params={"id": subscription_id}
    ) is not None


def ensure_subscription(slug: str) -> bool:
    user_id = broadcaster_id(slug)
    if not user_id:
        log.error(f"Kick: could not resolve broadcaster id for {slug}")
        return False
    for entry in list_subscriptions():
        same_event = entry.get("event") == LIVESTREAM_EVENT
        same_user  = entry.get("broadcaster_user_id") == user_id
        if same_event and same_user and entry.get("method") == WEBHOOK_METHOD:
            log.info(f"Kick: already subscribed to {LIVESTREAM_EVENT} for {slug}")
            return True
    if subscribe(user_id):
        log.info(f"Kick: subscribed to {LIVESTREAM_EVENT} for {slug}")
        return True
    return False


def reset_public_key() -> None:
    global _public_key, _key_attempted_at
    with _key_lock:
        _public_key = None
        _key_attempted_at = 0.0


def public_key() -> rsa.RSAPublicKey | None:
    global _public_key, _key_attempted_at
    with _key_lock:
        if _public_key is not None:
            return _public_key
        if time.time() - _key_attempted_at < KEY_FETCH_COOLDOWN:
            return None
        _key_attempted_at = time.time()
    try:
        response = requests.get(PUBLIC_KEY_URL, timeout=HTTP_TIMEOUT)
        response.raise_for_status()
        pem = (response.json().get("data") or {}).get("public_key")
        if not pem:
            log.error("Kick public key missing from response")
            return None
        loaded = load_public_key(pem)
    except Exception as error:
        log.error(f"Kick public key fetch failed: {error}")
        return None
    with _key_lock:
        _public_key = loaded
    return loaded


def load_public_key(pem: str) -> rsa.RSAPublicKey:
    return serialization.load_pem_public_key(pem.encode("utf-8"))  # type: ignore[return-value]


def signed_message(message_id: str, timestamp: str, body: bytes) -> bytes:
    return f"{message_id}.{timestamp}.".encode() + body


def timestamp_fresh(timestamp: str, tolerance: int = TIMESTAMP_TOLERANCE) -> bool:
    if not timestamp:
        return False
    try:
        sent = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        try:
            sent = datetime.fromtimestamp(int(timestamp), tz=timezone.utc)
        except (ValueError, OSError, OverflowError):
            return False
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=timezone.utc)
    return abs((datetime.now(timezone.utc) - sent).total_seconds()) <= tolerance


def _verify_with(
    key: rsa.RSAPublicKey, message_id: str, timestamp: str, body: bytes, signature: str
) -> bool:
    try:
        key.verify(
            base64.b64decode(signature),
            signed_message(message_id, timestamp, body),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        return True
    except (InvalidSignature, ValueError, TypeError, binascii.Error):
        return False


def _may_refresh_key() -> bool:
    global _key_refreshed_at
    with _key_lock:
        now = time.time()
        if now - _key_refreshed_at < KEY_REFRESH_COOLDOWN:
            return False
        _key_refreshed_at = now
        return True


def verify_signature(
    message_id: str,
    timestamp: str,
    body: bytes,
    signature: str,
    key: rsa.RSAPublicKey | None = None,
) -> bool:
    if not message_id or not timestamp or not signature:
        return False
    if key is not None:
        return _verify_with(key, message_id, timestamp, body, signature)

    current = public_key()
    if current and _verify_with(current, message_id, timestamp, body, signature):
        return True
    if current is None or not _may_refresh_key():
        return False

    reset_public_key()
    rotated = public_key()
    if rotated is None:
        return False
    log.warning("[Kick] refetched signing key after a verification failure")
    return _verify_with(rotated, message_id, timestamp, body, signature)
