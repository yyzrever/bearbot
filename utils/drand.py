import asyncio
import hashlib
import math
import time
from typing import Any, Iterable

import aiohttp

DRAND_CHAIN_HASH = "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"
DRAND_GENESIS    = 1692803367
DRAND_PERIOD     = 3
DRAND_MIRRORS    = (
    "https://api.drand.sh",
    "https://api2.drand.sh",
    "https://api3.drand.sh",
    "https://drand.cloudflare.com",
)

MIN_COMMIT_MARGIN = 15
MAX_WAIT          = 300


def round_for_timestamp(ts: int) -> int:
    return max(1, math.ceil((ts - DRAND_GENESIS) / DRAND_PERIOD) + 1)


def round_available_at(round_no: int) -> int:
    return DRAND_GENESIS + (round_no - 1) * DRAND_PERIOD


def draw_round(ts: int, min_margin: int = MIN_COMMIT_MARGIN) -> int:
    round_no = round_for_timestamp(ts) + 1
    while round_available_at(round_no) - ts < min_margin:
        round_no += 1
    return round_no


def round_url(round_no: int) -> str:
    return f"{DRAND_MIRRORS[0]}/v2/beacons/quicknet/rounds/{round_no}"


def normalize_ids(user_ids: Iterable[Any]) -> list[int]:
    return sorted({int(u) for u in user_ids})


def entrant_string(user_ids: Iterable[Any]) -> str:
    return ",".join(str(u) for u in normalize_ids(user_ids))


def entrant_hash(user_ids: Iterable[Any]) -> str:
    return hashlib.sha256(entrant_string(user_ids).encode()).hexdigest()


def parse_id_list(raw: str | None) -> list[int]:
    if not raw:
        return []
    parsed = []
    for chunk in raw.split(","):
        token = chunk.strip()
        if not token:
            continue
        try:
            parsed.append(int(token))
        except ValueError:
            continue
    return parsed


def format_id_list(user_ids: Iterable[Any]) -> str:
    return ",".join(str(u) for u in user_ids)


def draw_steps(
    randomness: str,
    user_ids: Iterable[Any],
    count: int,
    exclude: Iterable[Any] | None = None,
) -> list[dict]:
    base  = entrant_string(user_ids)
    pool  = sorted(set(normalize_ids(user_ids)) - set(normalize_ids(exclude or [])))
    steps: list[dict] = []
    draw  = 0
    while pool and len(steps) < count:
        preimage = f"{randomness}:{base}:{draw}"
        digest   = hashlib.sha256(preimage.encode()).hexdigest()
        value    = int(digest, 16)
        snapshot = list(pool)
        index    = value % len(snapshot)
        steps.append({
            "draw":      draw,
            "preimage":  preimage,
            "digest":    digest,
            "integer":   str(value),
            "pool":      snapshot,
            "pool_size": len(snapshot),
            "index":     index,
            "winner":    pool.pop(index),
        })
        draw += 1
    return steps


def select_winners(
    randomness: str,
    user_ids: Iterable[Any],
    count: int,
    exclude: Iterable[Any] | None = None,
) -> list[int]:
    return [step["winner"] for step in draw_steps(randomness, user_ids, count, exclude)]


def randomness_from_signature(signature: str) -> str:
    try:
        return hashlib.sha256(bytes.fromhex(signature)).hexdigest()
    except ValueError:
        return ""


def beacon_from_payload(data: Any, round_no: int) -> dict | None:
    if not isinstance(data, dict):
        return None
    signature = str(data.get("signature") or "")
    provided  = str(data.get("randomness") or "")
    derived   = randomness_from_signature(signature) if signature else ""
    if provided and derived and provided != derived:
        return None
    value = provided or derived
    if not value:
        return None
    return {
        "round":      int(data.get("round", round_no)),
        "randomness": value,
        "signature":  signature,
    }


async def _fetch_one(session: aiohttp.ClientSession, url: str, round_no: int) -> dict | None:
    try:
        async with session.get(url) as resp:
            if resp.status != 200:
                return None
            return beacon_from_payload(await resp.json(content_type=None), round_no)
    except Exception:
        return None


async def fetch_drand_round(round_no: int, attempts: int = 4, timeout: int = 10) -> dict | None:
    paths = (
        f"/v2/beacons/quicknet/rounds/{round_no}",
        f"/{DRAND_CHAIN_HASH}/public/{round_no}",
    )
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    for attempt in range(attempts):
        try:
            async with aiohttp.ClientSession(timeout=client_timeout) as session:
                for base in DRAND_MIRRORS:
                    for path in paths:
                        beacon = await _fetch_one(session, base + path, round_no)
                        if beacon:
                            return beacon
        except Exception:
            pass
        if attempt < attempts - 1:
            await asyncio.sleep(2 * (attempt + 1))
    return None


async def wait_for_round(round_no: int, max_wait: int = MAX_WAIT) -> dict | None:
    delay = round_available_at(round_no) - int(time.time())
    if delay > max_wait:
        return None
    if delay > 0:
        await asyncio.sleep(delay + 2)
    return await fetch_drand_round(round_no)


def wrap_ids(user_ids: Iterable[Any], per_line: int = 8, indent: str = "    ") -> str:
    ids = list(user_ids)
    rows = [
        indent + " ".join(f"{u}," for u in ids[i:i + per_line])
        for i in range(0, len(ids), per_line)
    ]
    return "\n".join(rows)


def page_snippet(user_ids: Iterable[Any], rounds: list) -> str:
    entrants = normalize_ids(user_ids)
    lines = []
    for randomness, labels, removed in rounds:
        gone = normalize_ids(removed or [])
        gone_txt = "[" + ", ".join(str(u) for u in gone) + "]" if gone else "[]"
        label_txt = "[" + ", ".join(f'"{label}"' for label in labels) + "]"
        lines.append(f'    ("{randomness}", {label_txt}, {gone_txt}),')
    return (
        "import hashlib\n\n"
        f"entrants = [\n{wrap_ids(entrants)}\n]\n\n"
        "rounds = [\n"
        + "\n".join(lines)
        + "\n]\n\n"
        'base = ",".join(str(x) for x in sorted(entrants))\n\n'
        "for randomness, labels, removed in rounds:\n"
        "    pool = sorted(set(entrants) - set(removed))\n"
        "    for n, label in enumerate(labels):\n"
        "        digest = hashlib.sha256(\n"
        '            f"{randomness}:{base}:{n}".encode("utf-8")\n'
        "        ).hexdigest()\n"
        "        size   = len(pool)\n"
        "        index  = int(digest, 16) % size\n"
        "        winner = pool.pop(index)\n"
        '        print(f"{label}  entries={size}  index={index}  winner={winner}")\n'
    )
