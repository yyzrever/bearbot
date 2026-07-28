import aiohttp

from utils.config import FOOTER_TEXT
from utils.helpers import log, quiet

API_BASE        = "https://discord.com/api/v10"
COMPONENTS_V2   = 32768
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)

TEXT_DISPLAY = 10
SEPARATOR    = 14
ACTION_ROW   = 1
BUTTON       = 2
CONTAINER    = 17

STYLE_PRIMARY   = 1
STYLE_SECONDARY = 2
STYLE_DANGER    = 4
STYLE_LINK      = 5


def components_to_text(components: list, include_buttons: bool = False) -> str:
    parts = []
    for component in components:
        kind = component.get("type")
        if kind == CONTAINER:
            parts.append(components_to_text(component.get("components", []), include_buttons))
        elif kind == TEXT_DISPLAY:
            parts.append(component.get("content", "").strip() if not include_buttons
                         else component.get("content", ""))
        elif kind == SEPARATOR:
            parts.append("---")
        elif kind == ACTION_ROW and include_buttons:
            labels = [
                button.get("label", "")
                for button in component.get("components", [])
                if button.get("label")
            ]
            parts.append(" ".join(f"[{label}]" for label in labels) if labels else "")
    return "\n".join(part for part in parts if part)


def _headers(bot_token: str | None) -> dict:
    return {"Authorization": f"Bot {bot_token}", "Content-Type": "application/json"}


async def _read_json(response: aiohttp.ClientResponse) -> dict:
    try:
        data = await response.json(content_type=None)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


async def open_dm_channel(bot_token: str | None, user_id: int) -> int:
    async with aiohttp.ClientSession(timeout=REQUEST_TIMEOUT) as session:
        async with session.post(
            f"{API_BASE}/users/@me/channels",
            headers=_headers(bot_token),
            json={"recipient_id": str(user_id)},
        ) as response:
            data = await _read_json(response)
            if response.status not in (200, 201):
                raise RuntimeError(f"DM channel open failed {response.status}: {data}")
            return int(data["id"])


async def send_components_v2(bot_token: str | None, channel_id: int, payload: dict) -> dict:
    async with aiohttp.ClientSession(timeout=REQUEST_TIMEOUT) as session:
        async with session.post(
            f"{API_BASE}/channels/{channel_id}/messages",
            headers=_headers(bot_token),
            json=payload,
        ) as response:
            data = await _read_json(response)
            if response.status not in (200, 201):
                log.error(f"Components V2 error {response.status}: {data}")
            return data


async def send_dm_v2(bot_token: str | None, user_id: int, payload: dict) -> None:
    with quiet("send dm"):
        channel_id = await open_dm_channel(bot_token, user_id)
        await send_components_v2(bot_token, channel_id, payload)


def v2_payload(*components: dict, flags: int = COMPONENTS_V2) -> dict:
    return {"components": [{"type": CONTAINER, "components": list(components)}], "flags": flags}


def v2_text(content: str) -> dict:
    return {"type": TEXT_DISPLAY, "content": content}


def v2_divider(spacing: int = 1) -> dict:
    return {"type": SEPARATOR, "divider": True, "spacing": spacing}


def v2_no_divider(spacing: int = 1) -> dict:
    return {"type": SEPARATOR, "divider": False, "spacing": spacing}


def v2_button_row(*buttons: dict) -> dict:
    return {"type": ACTION_ROW, "components": list(buttons)}


def v2_button(label: str, custom_id: str, style: int = STYLE_SECONDARY, emoji: str | None = None) -> dict:
    button: dict = {"type": BUTTON, "style": style, "label": label, "custom_id": custom_id}
    if emoji:
        button["emoji"] = {"name": emoji}
    return button


def v2_link_button(label: str, url: str) -> dict:
    return {"type": BUTTON, "style": STYLE_LINK, "label": label, "url": url}


def v2_footer() -> dict:
    return v2_text(FOOTER_TEXT)
