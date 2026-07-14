import asyncio
import sqlite3

import aiohttp
import discord

from utils.config import OWNER_ROLE, ADMIN_ROLE, MANAGER_ROLE, MOD_ROLE, ADMIN_USER_IDS, FOOTER_TEXT

ROLE_HIERARCHY = [OWNER_ROLE, ADMIN_ROLE, MANAGER_ROLE, MOD_ROLE]


def make_embed(**kwargs) -> discord.Embed:
    embed = discord.Embed(**kwargs)
    embed.set_footer(text=FOOTER_TEXT)
    return embed


def is_mod_member(member: discord.Member) -> bool:
    if member.guild_permissions.administrator:
        return True
    if member.id in ADMIN_USER_IDS:
        return True
    role_ids = {r.id for r in member.roles}
    return bool(role_ids & set(ROLE_HIERARCHY))


def is_mod_interaction(interaction: discord.Interaction) -> bool:
    if not isinstance(interaction.user, discord.Member):
        return False
    return is_mod_member(interaction.user)


async def auto_delete(msg: discord.Message, delay: int = 15) -> None:
    await asyncio.sleep(delay)
    try:
        await msg.delete()
    except Exception:
        pass


async def open_dm_channel(bot_token: str | None, user_id: int) -> int:
    headers = {"Authorization": f"Bot {bot_token}", "Content-Type": "application/json"}
    async with aiohttp.ClientSession() as session:
        async with session.post(
            "https://discord.com/api/v10/users/@me/channels",
            headers=headers,
            json={"recipient_id": str(user_id)},
        ) as resp:
            data = await resp.json()
            return int(data["id"])


async def send_components_v2(bot_token: str | None, channel_id: int, payload: dict) -> dict:
    url     = f"https://discord.com/api/v10/channels/{channel_id}/messages"
    headers = {"Authorization": f"Bot {bot_token}", "Content-Type": "application/json"}
    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, json=payload) as resp:
            data = await resp.json()
            if resp.status not in (200, 201):
                print(f"Components V2 error {resp.status}: {data}")
            return data


async def send_dm_v2(bot_token: str | None, user_id: int, payload: dict) -> None:
    try:
        dm_channel_id = await open_dm_channel(bot_token, user_id)
        await send_components_v2(bot_token, dm_channel_id, payload)
    except Exception:
        pass


def v2_payload(*components: dict, flags: int = 32768) -> dict:
    return {"components": [{"type": 17, "components": list(components)}], "flags": flags}


def v2_text(content: str) -> dict:
    return {"type": 10, "content": content}


def v2_divider(spacing: int = 1) -> dict:
    return {"type": 14, "divider": True, "spacing": spacing}


def v2_no_divider(spacing: int = 1) -> dict:
    return {"type": 14, "divider": False, "spacing": spacing}


def v2_button_row(*buttons: dict) -> dict:
    return {"type": 1, "components": list(buttons)}


def v2_button(label: str, custom_id: str, style: int = 2, emoji: str | None = None) -> dict:
    button: dict = {"type": 2, "style": style, "label": label, "custom_id": custom_id}
    if emoji:
        button["emoji"] = {"name": emoji}
    return button


def v2_link_button(label: str, url: str) -> dict:
    return {"type": 2, "style": 5, "label": label, "url": url}


def v2_footer() -> dict:
    return v2_text(FOOTER_TEXT)


async def run_db_query(db_path: str, query: str, params: tuple = (), fetch: str = "none") -> object:
    def _ex() -> object:
        with sqlite3.connect(db_path, timeout=20) as conn:
            conn.isolation_level = None
            cur = conn.cursor()
            cur.execute(query, params)
            if fetch == "one":
                return cur.fetchone()
            if fetch == "all":
                return cur.fetchall()
            return None
    return await asyncio.to_thread(_ex)
