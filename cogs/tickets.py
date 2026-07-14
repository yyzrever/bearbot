import io
import json
import re
import base64
import sqlite3
import aiohttp
import asyncio
import os
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from utils.config import (
    DATA_DIR, APP_BASE_URL,
    TICKET_LOGS     as LOG_CHANNEL_ID,
    SUPPORT_CHANNEL as PANEL_CHANNEL_ID,
    TICKET_CATEGORY as TICKET_CATEGORY_ID,
    MOD_ROLES       as MOD_ROLE_IDS,
    OWNER_ROLE      as OWNER_ROLE_ID,
    VERIFIED_ROLE   as REQUIRED_ROLE_ID,
    FOOTER_TEXT,
)
from utils.secrets import UPLOAD_SECRET
from utils.helpers import (
    send_components_v2,
    send_dm_v2,
    v2_payload,
    v2_text,
    v2_divider,
    v2_button_row,
    v2_button,
    v2_link_button,
    v2_footer,
    run_db_query,
    is_mod_interaction,
    is_mod_member,
)

DB_PATH      = os.path.join(DATA_DIR, "tickets.db")
TRANSCRIPT_UPLOAD_URL = f"{APP_BASE_URL}/transcript/upload"


def init_db() -> None:
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS active_tickets (
                channel_id  INTEGER PRIMARY KEY,
                user_id     INTEGER,
                guild_id    INTEGER,
                opened_at   INTEGER
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_attachment_map (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id    INTEGER,
                message_id    INTEGER,
                filename      TEXT,
                permanent_url TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_logs (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id        INTEGER,
                guild_id       INTEGER,
                channel_name   TEXT,
                opened_at      INTEGER,
                closed_by      TEXT,
                reason         TEXT,
                closed_at      INTEGER,
                transcript     TEXT,
                transcript_url TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS ticket_messages (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id    INTEGER,
                message_id    INTEGER,
                author_id     INTEGER,
                author_name   TEXT,
                author_avatar TEXT,
                content       TEXT,
                is_v2         INTEGER DEFAULT 0,
                sent_at       INTEGER
            )
        """)
        try:
            conn.execute("ALTER TABLE ticket_logs ADD COLUMN transcript_url TEXT")
        except sqlite3.OperationalError:
            pass
        conn.commit()


async def run_query(query: str, params: tuple = (), fetch: str = "none") -> object:
    return await run_db_query(DB_PATH, query, params, fetch)


async def save_message_to_db(
    channel_id: int, message_id: int, author_id: int,
    author_name: str, author_avatar: str,
    content: str, is_v2: bool, sent_at: int,
) -> None:
    await run_query(
        """INSERT OR IGNORE INTO ticket_messages
           (channel_id, message_id, author_id, author_name, author_avatar, content, is_v2, sent_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (channel_id, message_id, author_id, author_name, author_avatar, content, 1 if is_v2 else 0, sent_at),
    )


async def send_and_log_v2(bot_token: str | None, channel_id: int, payload: dict, bot_user: discord.ClientUser) -> None:
    headers = {"Authorization": f"Bot {bot_token}", "Content-Type": "application/json"}
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"https://discord.com/api/v10/channels/{channel_id}/messages",
            headers=headers,
            data=json.dumps(payload),
        ) as resp:
            resp_data = await resp.json()

    msg_id     = int(resp_data.get("id", 0))
    sent_ts    = int(datetime.now(timezone.utc).timestamp())
    avatar_url = str(bot_user.display_avatar.url) if bot_user.display_avatar else ""

    def _extract(components: list) -> str:
        parts = []
        for comp in components:
            t = comp.get("type")
            if t == 17:
                parts.append(_extract(comp.get("components", [])))
            elif t == 10:
                txt = comp.get("content", "").strip()
                if txt:
                    parts.append(txt)
            elif t == 14:
                parts.append("---")
        return "\n".join(p for p in parts if p)

    text = _extract(payload.get("components", []))
    if text and msg_id:
        await save_message_to_db(channel_id, msg_id, bot_user.id, bot_user.display_name, avatar_url, text, True, sent_ts)


async def fetch_as_base64(url: str) -> tuple[str, str] | None:
    MIME_MAP = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
    ext  = url.split("?")[0].rsplit(".", 1)[-1].lower() if "." in url else ""
    mime = MIME_MAP.get(ext, "image/png")
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    return None
                data = await resp.read()
        return mime, base64.b64encode(data).decode("utf-8")
    except Exception:
        return None


def _ticket_controls_raw() -> list[dict]:
    return [
        v2_button("Close Ticket", "ticket_close_btn", 4, "🗑️"),
        v2_button("Add User", "ticket_add_btn", 1, "➕"),
        v2_button("Remove User", "ticket_remove_btn", 2, "➖"),
    ]


async def _upload_transcript(transcript_bytes: bytes) -> str | None:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                TRANSCRIPT_UPLOAD_URL,
                data=transcript_bytes,
                headers={"Content-Type": "text/html; charset=utf-8", "X-Upload-Token": UPLOAD_SECRET},
            ) as resp:
                data = await resp.json()
                url  = data.get("url")
                print(f"[transcript] upload status={resp.status} url={url}")
                return url
    except Exception as e:
        print(f"[transcript] upload failed: {e}")
        return None


async def _send_dm_closed(
    bot_token: str | None,
    user_id: int,
    guild_name: str,
    channel_name: str,
    opened_epoch: str,
    closed_epoch: str,
    closed_by: str,
    reason: str = "No reason provided",
    transcript_url: str | None = None,
) -> None:
    components = [
        v2_text(f"## 🎫 Ticket Closed in {guild_name}'s server"),
        v2_divider(),
        v2_text(
            f"**Ticket Name:** {channel_name}\n"
            f"**Created At:** {opened_epoch}\n"
            f"**Closed At:** {closed_epoch}\n"
            f"**Closed By:** {closed_by}\n"
            f"**Reason:** {reason}"
        ),
    ]
    if transcript_url:
        components.append(v2_button_row(v2_link_button("📄 View Transcript", transcript_url)))
    components.append(v2_footer())
    await send_dm_v2(bot_token, user_id, v2_payload(*components))


def extract_v2_text(msg: discord.Message) -> str:
    raw        = getattr(msg, "_raw_data", None) or {}
    components = raw.get("components", [])

    def render(comp: dict) -> str:
        t = comp.get("type")
        if t == 17:
            return "\n".join(p for p in (render(c) for c in comp.get("components", [])) if p)
        if t == 10:
            return comp.get("content", "")
        if t == 14:
            return "---"
        if t == 1:
            labels = [btn.get("label", "") for btn in comp.get("components", []) if btn.get("label")]
            return " ".join(f"[{l}]" for l in labels) if labels else ""
        return ""

    return "\n".join(p for p in (render(c) for c in components) if p)


async def generate_html_transcript(bot: commands.Bot, channel: discord.TextChannel) -> bytes:
    rows = await run_query(
        "SELECT message_id, author_id, author_name, author_avatar, content, is_v2, sent_at "
        "FROM ticket_messages WHERE channel_id=? ORDER BY sent_at ASC, id ASC",
        (channel.id,), "all",
    )

    guild = channel.guild

    def resolve_user(uid: int) -> str:
        m = guild.get_member(uid)
        return m.display_name if m else str(uid)

    def resolve_channel(cid: int) -> str:
        ch = guild.get_channel(cid)
        return f"#{ch.name}" if ch else "#unknown-channel"

    def resolve_role(rid: int) -> str:
        role = guild.get_role(rid)
        return f"@{role.name}" if role else "@unknown-role"

    def render_markdown(text: str) -> str:
        url_store: list[str] = []

        text = re.sub(r'<@!?(\d+)>',  lambda m: f'[[MENTION]]@{resolve_user(int(m.group(1)))}[[/MENTION]]', text)
        text = re.sub(r'<#(\d+)>',    lambda m: f'[[CHAN]]{resolve_channel(int(m.group(1)))}[[/CHAN]]', text)
        text = re.sub(r'<@&(\d+)>',   lambda m: f'[[ROLE]]{resolve_role(int(m.group(1)))}[[/ROLE]]', text)

        def stash_url(m: re.Match) -> str:
            idx = len(url_store)
            url_store.append(m.group(0))
            return f'[[URL:{idx}]]'
        text = re.sub(r'https?://\S+', stash_url, text)
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        text = re.sub(r'\[\[MENTION\]\](.+?)\[\[/MENTION\]\]', r'<span class="mention">\1</span>', text)
        text = re.sub(r'\[\[CHAN\]\](.+?)\[\[/CHAN\]\]',       r'<span class="mention">\1</span>', text)
        text = re.sub(r'\[\[ROLE\]\](.+?)\[\[/ROLE\]\]',       r'<span class="mention role-mention">\1</span>', text)

        def restore_url(m: re.Match) -> str:
            url   = url_store[int(m.group(1))]
            lower = url.lower().split("?")[0]
            if any(lower.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".gif", ".webp")):
                return f'<img src="{url}" style="max-width:300px;max-height:200px;border-radius:6px;margin-top:4px;display:block;" loading="lazy">'
            if "tenor.com/view/" in lower or "giphy.com/" in lower or "tenor.com/gif" in lower:
                return f'<img src="{url}" style="max-width:300px;max-height:200px;border-radius:6px;margin-top:4px;display:block;" loading="lazy">'
            if "cdn.discordapp.com/stickers/" in lower or "media.discordapp.net/stickers/" in lower:
                return f'<br><img src="{url}" style="max-width:160px;max-height:160px;border-radius:6px;margin-top:4px;" loading="lazy" title="Sticker"><br>'
            return f'<a href="{url}" target="_blank" style="color:#00aff4;">{url}</a>'
        text = re.sub(r'\[\[URL:(\d+)\]\]', restore_url, text)
        text = re.sub(r'^## (.+)$', r'<h3>\1</h3>', text, flags=re.MULTILINE)
        text = re.sub(r'^---$',     r'<hr class="v2-divider">', text, flags=re.MULTILINE)
        text = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', text)
        return text.replace("\n", "<br>")

    rows_html = ""
    for message_id, author_id, author_name, author_avatar, content_raw, is_v2, sent_at in (rows or []):  # type: ignore[union-attr]
        ts         = datetime.fromtimestamp(sent_at, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        avatar_tag = f'<img class="avatar" src="{author_avatar}" alt="" loading="lazy">' if author_avatar else '<div class="avatar-placeholder"></div>'

        cached_attachments = await run_query(
            "SELECT filename, permanent_url FROM ticket_attachment_map WHERE channel_id=? AND message_id=?",
            (channel.id, message_id), "all",
        )

        emoji_map: dict[int, tuple[str, str]] = {}
        non_emoji_attachments: list[tuple[str, str]] = []
        for filename, url in (cached_attachments or []):  # type: ignore[union-attr]
            if filename.startswith("emoji:"):
                rest  = filename[6:]
                parts = rest.split(":", 1)
                if len(parts) == 2 and parts[0].isdigit():
                    emoji_map[int(parts[0])] = (parts[1], url)
                else:
                    emoji_map[len(emoji_map)] = (rest, url)
            else:
                non_emoji_attachments.append((filename, url))

        def _inject_emoji(m: re.Match) -> str:
            idx = int(m.group(1))
            if idx in emoji_map:
                name, eurl = emoji_map[idx]
                return f'<img src="{eurl}" alt=":{name}:" title=":{name}:" loading="lazy" style="width:22px;height:22px;vertical-align:middle;margin:0 2px;">'
            return ""

        content = render_markdown(content_raw or "")
        content = re.sub(r'\[\[EMOJI:(\d+)\]\]', _inject_emoji, content)

        attachments_html = ""
        for filename, url in non_emoji_attachments:
            if filename.startswith("sticker:"):
                sn = filename[8:]
                attachments_html += f'<div class="attachment"><img src="{url}" alt="{sn}" title="Sticker: {sn}" loading="lazy" style="max-width:160px;max-height:160px;border-radius:6px;margin-top:6px;"></div>'
            else:
                ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
                if ext in ("png", "jpg", "jpeg", "gif", "webp"):
                    attachments_html += f'<div class="attachment"><img src="{url}" alt="{filename}" loading="lazy" style="max-width:300px;max-height:200px;border-radius:6px;margin-top:6px;"></div>'
                elif ext in ("mp4", "mov", "webm"):
                    attachments_html += f'<div class="attachment"><video controls style="max-width:300px;max-height:200px;border-radius:6px;margin-top:6px;"><source src="{url}"><a href="{url}" target="_blank">▶️ {filename}</a></video></div>'
                else:
                    attachments_html += f'<div class="attachment"><a href="{url}" target="_blank">📎 {filename}</a></div>'

        content_div  = f'<div class="content">{content}</div>' if content.strip() else ""
        bubble_class = "bubble v2-bubble" if is_v2 else "bubble"
        rows_html += f"""
        <div class="message">
            {avatar_tag}
            <div class="{bubble_class}">
                <div class="meta"><span class="author">{author_name}</span><span class="ts">{ts}</span></div>
                {content_div}
                {attachments_html}
            </div>
        </div>"""

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Transcript — {channel.name}</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: #1e1f22; color: #dcddde; font-family: 'Segoe UI', sans-serif; font-size: 14px; padding: 24px; }}
  h1 {{ color: #ffffff; font-size: 20px; margin-bottom: 4px; }}
  .subtitle {{ color: #949ba4; font-size: 13px; margin-bottom: 24px; }}
  .message {{ display: flex; gap: 12px; margin-bottom: 16px; align-items: flex-start; }}
  .avatar, .avatar-placeholder {{ width: 38px; height: 38px; border-radius: 50%; flex-shrink: 0; background: #5865f2; }}
  .bubble {{ flex: 1; }}
  .bubble.v2-bubble {{ background: #2b2d31; border: 1px solid #3f4147; border-radius: 8px; padding: 12px 14px; }}
  .meta {{ display: flex; align-items: baseline; gap: 8px; margin-bottom: 4px; }}
  .author {{ color: #ffffff; font-weight: 600; }}
  .ts {{ color: #949ba4; font-size: 11px; }}
  .content {{ color: #dcddde; line-height: 1.6; word-break: break-word; }}
  .content h3 {{ color: #ffffff; font-size: 16px; margin-bottom: 6px; margin-top: 2px; }}
  .content strong {{ color: #ffffff; }}
  .v2-divider {{ border: none; border-top: 1px solid #3f4147; margin: 8px 0; }}
  .attachment {{ margin-top: 6px; }}
  .attachment a {{ color: #00aff4; text-decoration: none; }}
  .attachment a:hover {{ text-decoration: underline; }}
  hr {{ border: none; border-top: 1px solid #3f4147; margin: 20px 0; }}
  .mention {{ background: #3c4270; color: #c9cdfb; border-radius: 4px; padding: 0 4px; font-weight: 500; }}
  .role-mention {{ background: #3a3050; color: #d8b4fe; }}
</style>
</head>
<body>
  <h1>🎫 {channel.name}</h1>
  <p class="subtitle">Transcript exported by {FOOTER_TEXT} • {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")} UTC</p>
  <hr>
  {rows_html}
</body>
</html>"""
    return html.encode("utf-8")


async def close_ticket_final(bot: commands.Bot, channel: discord.TextChannel, staff: discord.Member, reason: str) -> None:
    ticket = await run_query("SELECT user_id, guild_id, opened_at FROM active_tickets WHERE channel_id=?", (channel.id,), "one")
    if not ticket:
        return
    user_id, guild_id, opened_at = ticket  # type: ignore[misc]

    try:
        user = await bot.fetch_user(user_id)
    except Exception:
        user = None

    transcript_bytes = await generate_html_transcript(bot, channel)
    transcript_url   = await _upload_transcript(transcript_bytes)
    closed_at        = int(datetime.now(timezone.utc).timestamp())
    opened_epoch     = f"<t:{opened_at}:f>" if opened_at else "Unknown"
    closed_epoch     = f"<t:{closed_at}:f>"
    transcript_btn   = v2_link_button("📄 View Transcript", transcript_url or APP_BASE_URL)

    if user:
        await _send_dm_closed(
            bot.http.token, user_id, channel.guild.name, channel.name,
            opened_epoch, closed_epoch, staff.name, reason, transcript_url,
        )

    user_mention = f"<@{user_id}>" if user else str(user_id)
    log_payload = v2_payload(
        v2_text("## 📂 Ticket Closed"),
        v2_divider(),
        v2_text(
            f"**Ticket:** {channel.name}\n"
            f"**User:** {user_mention}\n"
            f"**Closed By:** {staff.mention}\n"
            f"**Opened:** {opened_epoch}\n"
            f"**Closed:** {closed_epoch}\n"
            f"**Reason:** {reason}"
        ),
        v2_button_row(transcript_btn),
        v2_footer(),
    )
    await send_components_v2(bot.http.token, LOG_CHANNEL_ID, log_payload)

    await run_query(
        "INSERT INTO ticket_logs (user_id, guild_id, channel_name, opened_at, closed_by, reason, closed_at, transcript, transcript_url) VALUES (?,?,?,?,?,?,?,?,?)",
        (user_id, guild_id, channel.name, opened_at, staff.name, reason, closed_at, transcript_bytes.decode("utf-8"), transcript_url),
    )
    await run_query("DELETE FROM active_tickets WHERE channel_id=?", (channel.id,))
    await run_query("DELETE FROM ticket_attachment_map WHERE channel_id=?", (channel.id,))
    await run_query("DELETE FROM ticket_messages WHERE channel_id=?", (channel.id,))
    await channel.delete()


class CloseConfirmView(discord.ui.View):
    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(label="Yes, Close", style=discord.ButtonStyle.danger, emoji="✅", custom_id="ticket_confirm_yes")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(CloseReasonModal(self.bot))
        try:
            await interaction.message.delete()  # type: ignore[union-attr]
        except Exception:
            pass

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="❌", custom_id="ticket_confirm_cancel")
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()
        await interaction.message.delete()  # type: ignore[union-attr]


class CloseReasonModal(discord.ui.Modal, title="Close Ticket"):
    reason = discord.ui.TextInput(
        label="Reason",
        placeholder="Briefly explain why you are closing this ticket",
        style=discord.TextStyle.long,
        required=False,
        max_length=500,
    )

    def __init__(self, bot: commands.Bot):
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ticket = await run_query("SELECT user_id FROM active_tickets WHERE channel_id=?", (interaction.channel_id,), "one")
        if not ticket:
            await interaction.response.send_message("This is not an active ticket.", ephemeral=True)
            return
        final_reason = self.reason.value.strip() if self.reason.value and self.reason.value.strip() else "No reason provided"
        await interaction.response.defer()
        await close_ticket_final(self.bot, interaction.channel, interaction.user, final_reason)  # type: ignore[arg-type]


class AddUserSelectView(discord.ui.View):
    def __init__(self, bot: commands.Bot, channel: discord.TextChannel):
        super().__init__(timeout=60)
        self.bot     = bot
        self.channel = channel
        select       = discord.ui.UserSelect(placeholder="Select a user to add")

        async def callback(interaction: discord.Interaction) -> None:
            member = select.values[0]
            await self.channel.set_permissions(
                member, read_messages=True, send_messages=True,  # type: ignore[arg-type]
                attach_files=True, read_message_history=True, add_reactions=True,
            )
            await interaction.response.edit_message(
                content=f"➕ **{interaction.user.name}** added {member.mention} to this ticket.", view=None
            )
            await self.channel.send(f"➕ **{interaction.user.name}** added {member.mention} to this ticket.")

        select.callback = callback
        self.add_item(select)


class RemoveUserSelectView(discord.ui.View):
    def __init__(self, bot: commands.Bot, channel: discord.TextChannel, ticket_user_id: int, members: list):
        super().__init__(timeout=60)
        self.bot     = bot
        self.channel = channel
        options = [discord.SelectOption(label=m.display_name, value=str(m.id)) for m in members] or \
                  [discord.SelectOption(label="No removable users", value="none")]
        select = discord.ui.Select(placeholder="Select a user to remove", options=options)

        async def callback(interaction: discord.Interaction) -> None:
            if select.values[0] == "none":
                await interaction.response.edit_message(content="No removable users in this ticket.", view=None)
                return
            member = interaction.guild.get_member(int(select.values[0]))  # type: ignore[union-attr]
            if not member:
                await interaction.response.edit_message(content="User not found.", view=None)
                return
            await self.channel.set_permissions(member, overwrite=None)
            await interaction.response.edit_message(
                content=f"➖ **{interaction.user.name}** removed {member.mention} from this ticket.", view=None
            )
            await self.channel.send(f"➖ **{interaction.user.name}** removed {member.mention} from this ticket.")

        select.callback = callback
        self.add_item(select)


class TicketControls(discord.ui.View):
    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(label="Close Ticket", style=discord.ButtonStyle.danger, emoji="🗑️", custom_id="ticket_close_btn")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not is_mod_interaction(interaction):
            await interaction.response.send_message("Only admins can close tickets.", ephemeral=True)
            return
        ticket = await run_query("SELECT user_id FROM active_tickets WHERE channel_id=?", (interaction.channel_id,), "one")
        if not ticket:
            await interaction.response.send_message("This is not an active ticket.", ephemeral=True)
            return
        await interaction.response.send_message("Are you sure you want to close this ticket?", view=CloseConfirmView(self.bot), ephemeral=True)

    @discord.ui.button(label="Add User", style=discord.ButtonStyle.blurple, emoji="➕", custom_id="ticket_add_btn")
    async def add_user_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not is_mod_interaction(interaction):
            await interaction.response.send_message("Only admins can add users.", ephemeral=True)
            return
        await interaction.response.send_message("Select a user to add to this ticket:", view=AddUserSelectView(self.bot, interaction.channel), ephemeral=True)  # type: ignore[arg-type]

    @discord.ui.button(label="Remove User", style=discord.ButtonStyle.secondary, emoji="➖", custom_id="ticket_remove_btn")
    async def remove_user_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not is_mod_interaction(interaction):
            await interaction.response.send_message("Only admins can remove users.", ephemeral=True)
            return
        ticket = await run_query("SELECT user_id FROM active_tickets WHERE channel_id=?", (interaction.channel_id,), "one")
        if not ticket:
            await interaction.response.send_message("This is not an active ticket.", ephemeral=True)
            return
        removable = []
        for target, overwrite in interaction.channel.overwrites.items():  # type: ignore[union-attr]
            if not isinstance(target, discord.Member):
                continue
            if target.id == interaction.client.user.id:  # type: ignore[union-attr]
                continue
            if target.guild_permissions.administrator:
                continue
            target_role_ids = [r.id for r in target.roles]
            if any(mid in target_role_ids for mid in MOD_ROLE_IDS) or OWNER_ROLE_ID in target_role_ids:
                continue
            if overwrite.read_messages is True:
                removable.append(target)
        await interaction.response.send_message(
            "Select a user to remove from this ticket:",
            view=RemoveUserSelectView(self.bot, interaction.channel, ticket[0], removable),  # type: ignore[arg-type,index]
            ephemeral=True,
        )


class TicketModal(discord.ui.Modal, title="Ticket"):
    kick_user = discord.ui.TextInput(
        label="1) What's your Kick username",
        placeholder="Kick username",
        style=discord.TextStyle.short,
        required=True,
        max_length=50,
    )
    issue = discord.ui.TextInput(
        label="2) Please explain the issue",
        placeholder="Briefly explain the issue",
        style=discord.TextStyle.long,
        required=True,
        max_length=250,
    )

    def __init__(self, bot: commands.Bot):
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        existing = await run_query("SELECT channel_id FROM active_tickets WHERE user_id=? AND guild_id=?", (interaction.user.id, interaction.guild_id), "one")
        if existing:
            chan    = interaction.guild.get_channel(existing[0])  # type: ignore[union-attr,index]
            mention = chan.mention if chan else "your existing ticket"
            await interaction.response.send_message(
                f"You already have an open ticket: {mention}. Please continue there.", ephemeral=True
            )
            return

        category   = interaction.guild.get_channel(TICKET_CATEGORY_ID)  # type: ignore[union-attr]
        overwrites: dict = {
            interaction.guild.default_role: discord.PermissionOverwrite(read_messages=False),  # type: ignore[union-attr]
            interaction.user: discord.PermissionOverwrite(
                read_messages=True, send_messages=True, attach_files=True, read_message_history=True, add_reactions=True,
            ),
            interaction.guild.me: discord.PermissionOverwrite(  # type: ignore[union-attr]
                read_messages=True, send_messages=True, manage_channels=True,
                manage_messages=True, attach_files=True, read_message_history=True,
            ),
        }
        for role_id in MOD_ROLE_IDS:
            role = interaction.guild.get_role(role_id)  # type: ignore[union-attr]
            if role:
                overwrites[role] = discord.PermissionOverwrite(
                    read_messages=True, send_messages=True, attach_files=True,
                    read_message_history=True, add_reactions=True, manage_messages=True,
                )
        owner_role_obj = interaction.guild.get_role(OWNER_ROLE_ID)  # type: ignore[union-attr]
        if owner_role_obj:
            overwrites[owner_role_obj] = discord.PermissionOverwrite(
                read_messages=True, send_messages=True, attach_files=True,
                read_message_history=True, add_reactions=True, manage_messages=True,
            )

        channel   = await interaction.guild.create_text_channel(name=f"ticket-{interaction.user.name}", category=category, overwrites=overwrites)  # type: ignore[union-attr,arg-type]
        opened_at = int(datetime.now(timezone.utc).timestamp())
        await run_query("INSERT INTO active_tickets (channel_id, user_id, guild_id, opened_at) VALUES (?,?,?,?)", (channel.id, interaction.user.id, interaction.guild_id, opened_at))
        await channel.send(content=f"<@&{MOD_ROLE_IDS[0]}>")

        welcome_payload = v2_payload(
            v2_text("## 🎫 Ticket Created"),
            v2_divider(),
            v2_text(
                f"Welcome {interaction.user.mention}, thank you for reaching out to our support team! "
                "Please describe your issue and we will get back to you as soon as possible."
            ),
            {"type": 1, "components": _ticket_controls_raw()},
            v2_footer(),
        )
        await send_and_log_v2(self.bot.http.token, channel.id, welcome_payload, self.bot.user)  # type: ignore[arg-type]

        answers_payload = v2_payload(
            v2_text(
                f"**1) What's your Kick username**\n{self.kick_user.value}\n"
                f"**2) Please explain the issue**\n{self.issue.value}"
            ),
            v2_footer(),
        )
        await send_and_log_v2(self.bot.http.token, channel.id, answers_payload, self.bot.user)  # type: ignore[arg-type]
        await interaction.response.send_message(f"Your ticket has been opened: {channel.mention}", ephemeral=True)


class LauncherView(discord.ui.View):
    def __init__(self, bot: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(label="📩 Open Ticket", style=discord.ButtonStyle.blurple, custom_id="ticket_launch_btn")
    async def launch(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        user_role_ids = [r.id for r in interaction.user.roles]  # type: ignore[union-attr]
        if REQUIRED_ROLE_ID not in user_role_ids:
            required_role = interaction.guild.get_role(REQUIRED_ROLE_ID)  # type: ignore[union-attr]
            mention       = required_role.mention if required_role else f"<@&{REQUIRED_ROLE_ID}>"
            await interaction.response.send_message(
                f"You don't have the required roles ({mention}) to open a ticket.", ephemeral=True
            )
            return
        await interaction.response.send_modal(TicketModal(self.bot))


class LogsDropdownView(discord.ui.View):
    def __init__(self, user: discord.User, logs: list, page: int = 0):
        super().__init__(timeout=180)
        self.user = user
        self.logs = logs
        self.page = page
        self._build(logs, page)

    def _build(self, logs: list, page: int) -> None:
        self.clear_items()
        start   = page * 25
        end     = min(start + 25, len(logs))
        current = logs[start:end]
        options = []
        for i, log in enumerate(current):
            log_id, user_id, guild_id, channel_name, opened_at, closed_by, reason, closed_at, transcript = log[:9]
            date_str   = datetime.fromtimestamp(closed_at, tz=timezone.utc).strftime('%b %d, %Y') if closed_at else "Unknown"
            reason_str = (reason or "No reason provided")[:50]
            options.append(discord.SelectOption(label=channel_name[:100], description=f"{date_str} | {reason_str}", value=str(start + i)))
        select = discord.ui.Select(placeholder="Select a ticket to view transcript", options=options)

        async def select_callback(interaction: discord.Interaction) -> None:
            try:
                idx             = int(select.values[0])
                log             = self.logs[idx]
                transcript_url  = log[9] if len(log) > 9 else None
                transcript_text = log[8]
                if transcript_url:
                    await interaction.response.send_message(f"📄 **Transcript:** {transcript_url}", ephemeral=True)
                elif transcript_text:
                    html_bytes = io.BytesIO(transcript_text.encode())
                    await interaction.response.send_message(file=discord.File(html_bytes, filename=f"transcript-{log[3]}.html"), ephemeral=True)
                else:
                    await interaction.response.send_message("No transcript available for this ticket.", ephemeral=True)
            except discord.errors.NotFound:
                pass

        select.callback = select_callback
        self.add_item(select)

        if len(logs) > 25:
            if page > 0:
                prev_btn = discord.ui.Button(label="Previous", style=discord.ButtonStyle.secondary)
                async def prev_cb(interaction: discord.Interaction) -> None:
                    await interaction.response.edit_message(view=LogsDropdownView(self.user, self.logs, self.page - 1))
                prev_btn.callback = prev_cb
                self.add_item(prev_btn)
            if end < len(logs):
                next_btn = discord.ui.Button(label="Next", style=discord.ButtonStyle.secondary)
                async def next_cb(interaction: discord.Interaction) -> None:
                    await interaction.response.edit_message(view=LogsDropdownView(self.user, self.logs, self.page + 1))
                next_btn.callback = next_cb
                self.add_item(next_btn)


class ActiveTicketsView(discord.ui.View):
    def __init__(self, rows: list, guild: discord.Guild):
        super().__init__(timeout=180)
        self.rows  = rows
        self.guild = guild
        self._build()

    def _build(self) -> None:
        options = []
        for channel_id, user_id, opened_at in self.rows[:25]:
            channel = self.guild.get_channel(channel_id)
            label   = channel.name if channel else f"Deleted ({channel_id})"
            desc    = f"User: {user_id} | Opened: {datetime.fromtimestamp(opened_at, tz=timezone.utc).strftime('%b %d, %Y')}" if opened_at else f"User: {user_id}"
            options.append(discord.SelectOption(label=label[:100], description=desc, value=str(channel_id)))
        select = discord.ui.Select(placeholder="Select a ticket to view details", options=options)

        async def select_callback(interaction: discord.Interaction) -> None:
            try:
                cid  = int(select.values[0])
                row  = next((r for r in self.rows if r[0] == cid), None)
                if not row:
                    await interaction.response.send_message("Ticket not found.", ephemeral=True)
                    return
                channel_id, user_id, opened_at = row
                channel    = self.guild.get_channel(channel_id)
                mention    = channel.mention if channel else f"Deleted ({channel_id})"
                opened_str = f"<t:{opened_at}:f>" if opened_at else "Unknown"
                await interaction.response.send_message(
                    f"**Ticket:** {mention}\n**User:** <@{user_id}>\n**Opened:** {opened_str}", ephemeral=True
                )
            except discord.errors.NotFound:
                pass

        select.callback = select_callback
        self.add_item(select)


class TicketCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        await asyncio.to_thread(init_db)
        self.bot.add_view(LauncherView(self.bot))
        self.bot.add_view(TicketControls(self.bot))

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        print("Ticket cog ready.")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not message.guild:
            return
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return

        ticket = await run_query("SELECT channel_id FROM active_tickets WHERE channel_id=?", (message.channel.id,), "one")
        if not ticket:
            return

        if not message.author.bot:
            prefix = self.bot.command_prefix
            if callable(prefix):
                prefix = await discord.utils.maybe_coroutine(prefix, self.bot, message)
            prefixes = (prefix,) if isinstance(prefix, str) else tuple(prefix)
            if message.content and message.content.startswith(prefixes):
                cmd_name = message.content.lstrip("".join(prefixes)).split()[0].lower() if message.content.strip() else ""
                if cmd_name == "close":
                    return

        if message.author.bot and message.flags.value & (1 << 15):
            return

        content_parts: list[str] = []
        if message.content:
            content_parts.append(message.content)

        if not message.author.bot:
            for sticker in message.stickers:
                ext         = "gif" if sticker.format in (discord.StickerFormatType.apng, discord.StickerFormatType.gif) else "png"
                sticker_url = f"https://media.discordapp.net/stickers/{sticker.id}.{ext}"
                result      = await fetch_as_base64(sticker_url)
                permanent   = f"data:{result[0]};base64,{result[1]}" if result else sticker_url
                await run_query(
                    "INSERT INTO ticket_attachment_map (channel_id, message_id, filename, permanent_url) VALUES (?,?,?,?)",
                    (message.channel.id, message.id, f"sticker:{sticker.name}", permanent),
                )

        embed_urls_to_suppress: set[str] = set()
        for embed in message.embeds:
            if embed.type == "gifv":
                gif_url = (
                    (embed.thumbnail.proxy_url if embed.thumbnail else None)
                    or (embed.thumbnail.url if embed.thumbnail else None)
                    or embed.url
                )
                if gif_url:
                    await run_query(
                        "INSERT INTO ticket_attachment_map (channel_id, message_id, filename, permanent_url) VALUES (?,?,?,?)",
                        (message.channel.id, message.id, "embed.gif", gif_url),
                    )
                if embed.url:
                    embed_urls_to_suppress.add(embed.url.strip())
                    embed_urls_to_suppress.add(embed.url.strip().split("?")[0].rstrip("/"))
            elif embed.type == "image" and embed.url:
                result    = await fetch_as_base64(embed.url)
                permanent = f"data:{result[0]};base64,{result[1]}" if result else embed.url
                await run_query(
                    "INSERT INTO ticket_attachment_map (channel_id, message_id, filename, permanent_url) VALUES (?,?,?,?)",
                    (message.channel.id, message.id, "embed.png", permanent),
                )
                embed_urls_to_suppress.add(embed.url.strip())

        has_embeds  = any(e.type in ("gifv", "image") for e in message.embeds)
        raw_content = "\n".join(content_parts) if content_parts else ""
        if not raw_content and not message.attachments and not message.stickers and not has_embeds:
            return

        emoji_index: list[tuple[str, str, str]] = []

        def _replace_emoji(m: re.Match) -> str:
            animated = m.group(1) == "a"
            name     = m.group(2)
            eid      = m.group(3)
            ext      = "gif" if animated else "webp"
            idx      = len(emoji_index)
            emoji_index.append((name, ext, eid))
            return f"[[EMOJI:{idx}]]"

        content = re.sub(r'<(a?):(\w+):(\d+)>', _replace_emoji, raw_content)

        def _strip_gif_urls(m: re.Match) -> str:
            url = m.group(0)
            low = url.lower()
            if "tenor.com/" in low or "giphy.com/" in low:
                return ""
            if url.strip() in embed_urls_to_suppress:
                return ""
            return url
        content = re.sub(r'https?://\S+', _strip_gif_urls, content).strip()

        avatar_url = str(message.author.display_avatar.url) if message.author.display_avatar else ""
        sent_at    = int(message.created_at.timestamp())
        await save_message_to_db(message.channel.id, message.id, message.author.id, message.author.display_name, avatar_url, content, False, sent_at)

        emoji_seen: set[str] = set()
        for idx, (name, ext, eid) in enumerate(emoji_index):
            if eid in emoji_seen:
                continue
            emoji_seen.add(eid)
            url       = f"https://cdn.discordapp.com/emojis/{eid}.{ext}"
            result    = await fetch_as_base64(url)
            permanent = f"data:{result[0]};base64,{result[1]}" if result else url
            await run_query(
                "INSERT INTO ticket_attachment_map (channel_id, message_id, filename, permanent_url) VALUES (?,?,?,?)",
                (message.channel.id, message.id, f"emoji:{idx}:{name}.{ext}", permanent),
            )

        if message.attachments:
            for attachment in message.attachments:
                ext = attachment.filename.rsplit(".", 1)[-1].lower() if "." in attachment.filename else ""
                if ext in ("png", "jpg", "jpeg", "gif", "webp"):
                    result    = await fetch_as_base64(attachment.url)
                    permanent = f"data:{result[0]};base64,{result[1]}" if result else attachment.url
                else:
                    permanent = attachment.url
                await run_query(
                    "INSERT INTO ticket_attachment_map (channel_id, message_id, filename, permanent_url) VALUES (?,?,?,?)",
                    (message.channel.id, message.id, attachment.filename, permanent),
                )

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        await run_query("DELETE FROM ticket_messages WHERE channel_id=? AND message_id=?", (payload.channel_id, payload.message_id))
        await run_query("DELETE FROM ticket_attachment_map WHERE channel_id=? AND message_id=?", (payload.channel_id, payload.message_id))

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        ticket = await run_query("SELECT channel_id FROM active_tickets WHERE channel_id=?", (payload.channel_id,), "one")
        if not ticket:
            return
        new_content = payload.data.get("content", "")
        if new_content:
            def _strip_gif(m: re.Match) -> str:
                low = m.group(0).lower()
                return "" if "tenor.com/" in low or "giphy.com/" in low else m.group(0)
            cleaned = re.sub(r'https?://\S+', _strip_gif, new_content).strip()
            await run_query("UPDATE ticket_messages SET content=? WHERE channel_id=? AND message_id=?", (cleaned, payload.channel_id, payload.message_id))
        for embed in payload.data.get("embeds", []):
            if embed.get("type") == "gifv":
                already = await run_query(
                    "SELECT id FROM ticket_attachment_map WHERE channel_id=? AND message_id=? AND filename='embed.gif'",
                    (payload.channel_id, payload.message_id), "one",
                )
                if already:
                    continue
                video     = embed.get("video", {})
                thumbnail = embed.get("thumbnail", {})
                gif_url   = video.get("url") or thumbnail.get("proxy_url") or thumbnail.get("url") or embed.get("url")
                if gif_url:
                    await run_query(
                        "INSERT INTO ticket_attachment_map (channel_id, message_id, filename, permanent_url) VALUES (?,?,?,?)",
                        (payload.channel_id, payload.message_id, "embed.gif", gif_url),
                    )

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        ticket = await run_query("SELECT channel_id, opened_at FROM active_tickets WHERE user_id=? AND guild_id=?", (member.id, member.guild.id), "one")
        if not ticket:
            return
        channel_id, opened_at = ticket  # type: ignore[misc]
        channel = member.guild.get_channel(channel_id)
        if not channel:
            await run_query("DELETE FROM active_tickets WHERE channel_id=?", (channel_id,))
            return

        transcript_bytes = await generate_html_transcript(self.bot, channel)  # type: ignore[arg-type]
        transcript_url   = await _upload_transcript(transcript_bytes)
        closed_at        = int(datetime.now(timezone.utc).timestamp())
        opened_epoch     = f"<t:{opened_at}:f>" if opened_at else "Unknown"
        closed_epoch     = f"<t:{closed_at}:f>"
        transcript_btn   = v2_link_button("📄 View Transcript", transcript_url or APP_BASE_URL)

        log_payload = v2_payload(
            v2_text("## 📂 Ticket Closed"),
            v2_divider(),
            v2_text(
                f"**Ticket:** {channel.name}\n"
                f"**User:** {member.mention}\n"
                f"**Closed By:** System\n"
                f"**Opened:** {opened_epoch}\n"
                f"**Closed:** {closed_epoch}\n"
                f"**Reason:** User left the server"
            ),
            v2_button_row(transcript_btn),
            v2_footer(),
        )
        await send_components_v2(self.bot.http.token, LOG_CHANNEL_ID, log_payload)

        await run_query(
            "INSERT INTO ticket_logs (user_id, guild_id, channel_name, opened_at, closed_by, reason, closed_at, transcript, transcript_url) VALUES (?,?,?,?,?,?,?,?,?)",
            (member.id, member.guild.id, channel.name, opened_at, "System", "User left the server", closed_at, transcript_bytes.decode("utf-8"), transcript_url),
        )
        await run_query("DELETE FROM active_tickets WHERE channel_id=?", (channel_id,))
        await run_query("DELETE FROM ticket_attachment_map WHERE channel_id=?", (channel_id,))
        await run_query("DELETE FROM ticket_messages WHERE channel_id=?", (channel_id,))
        await channel.delete()  # type: ignore[union-attr]

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        ticket = await run_query("SELECT user_id, guild_id, opened_at FROM active_tickets WHERE channel_id=?", (channel.id,), "one")
        if not ticket:
            return
        user_id, guild_id, opened_at = ticket  # type: ignore[misc]
        closed_at    = int(datetime.now(timezone.utc).timestamp())
        opened_epoch = f"<t:{opened_at}:f>" if opened_at else "Unknown"
        closed_epoch = f"<t:{closed_at}:f>"

        try:
            user_obj     = await self.bot.fetch_user(user_id)
            user_mention = user_obj.mention
        except Exception:
            user_obj     = None
            user_mention = f"<@{user_id}>"

        if isinstance(channel, discord.TextChannel):
            transcript_bytes = await generate_html_transcript(self.bot, channel)
            transcript_url   = await _upload_transcript(transcript_bytes)
            transcript_text  = transcript_bytes.decode("utf-8")
        else:
            transcript_url  = None
            transcript_text = ""

        transcript_btn = v2_link_button("📄 View Transcript", transcript_url or APP_BASE_URL)

        await _send_dm_closed(
            self.bot.http.token, user_id, channel.guild.name,  # type: ignore[union-attr]
            channel.name, opened_epoch, closed_epoch, "Channel deleted manually",
            "No reason provided", transcript_url,
        )

        await run_query(
            "INSERT INTO ticket_logs (user_id, guild_id, channel_name, opened_at, closed_by, reason, closed_at, transcript, transcript_url) VALUES (?,?,?,?,?,?,?,?,?)",
            (user_id, guild_id, channel.name, opened_at, "Manual deletion", "No reason provided", closed_at, transcript_text, transcript_url),
        )
        await run_query("DELETE FROM active_tickets WHERE channel_id=?", (channel.id,))
        await run_query("DELETE FROM ticket_attachment_map WHERE channel_id=?", (channel.id,))
        await run_query("DELETE FROM ticket_messages WHERE channel_id=?", (channel.id,))

        log_payload = v2_payload(
            v2_text("## 📂 Ticket Force Closed"),
            v2_divider(),
            v2_text(
                f"**Channel:** #{channel.name}\n"
                f"**User:** {user_mention}\n"
                f"**Closed:** {closed_epoch}\n"
                f"**Method:** Manual channel deletion"
            ),
            v2_button_row(transcript_btn),
            v2_footer(),
        )
        await send_components_v2(self.bot.http.token, LOG_CHANNEL_ID, log_payload)

    @app_commands.command(name="ticket_panel", description="Deploy the ticket panel to the configured channel")
    @app_commands.default_permissions(manage_guild=True)
    async def ticket_panel(self, interaction: discord.Interaction) -> None:
        if not is_mod_interaction(interaction):
            await interaction.response.send_message("You don't have permission to use this command.", ephemeral=True)
            return
        panel_channel = self.bot.get_channel(PANEL_CHANNEL_ID)
        if not panel_channel:
            await interaction.response.send_message("Panel channel not found.", ephemeral=True)
            return
        panel_payload = v2_payload(
            v2_text("## 🎫 Support Tickets"),
            v2_divider(),
            v2_text(
                "Click the button below to open a support ticket.\n"
                "Please describe your issue clearly so our team can assist you quickly."
            ),
            v2_button_row(v2_button("📩 Open Ticket", "ticket_launch_btn", 1)),
            v2_footer(),
        )
        await send_components_v2(self.bot.http.token, PANEL_CHANNEL_ID, panel_payload)
        await interaction.response.send_message("Ticket panel deployed.", ephemeral=True)

    @app_commands.command(name="ticket_logs", description="View closed ticket history for a user")
    @app_commands.describe(user="The user to look up ticket history for")
    @app_commands.default_permissions(manage_guild=True)
    async def ticket_logs(self, interaction: discord.Interaction, user: discord.User) -> None:
        if not is_mod_interaction(interaction):
            await interaction.response.send_message("You don't have permission to use this command.", ephemeral=True)
            return
        logs = await run_query(
            "SELECT id, user_id, guild_id, channel_name, opened_at, closed_by, reason, closed_at, transcript, transcript_url FROM ticket_logs WHERE user_id=? AND guild_id=? ORDER BY closed_at DESC",
            (user.id, interaction.guild_id), "all",
        )
        if not logs:
            await interaction.response.send_message(f"No ticket history found for {user.mention}.", ephemeral=True)
            return
        log_count = len(logs)  # type: ignore[arg-type]
        await interaction.response.send_message(
            f"Ticket history for **{user.name}** — {log_count} ticket(s) found. Select one to view the transcript.",
            view=LogsDropdownView(user, logs),  # type: ignore[arg-type]
            ephemeral=True,
        )

    @app_commands.command(name="active_tickets", description="View all currently open tickets")
    @app_commands.default_permissions(manage_guild=True)
    async def active_tickets(self, interaction: discord.Interaction) -> None:
        if not is_mod_interaction(interaction):
            await interaction.response.send_message("You don't have permission to use this command.", ephemeral=True)
            return
        rows = await run_query("SELECT channel_id, user_id, opened_at FROM active_tickets WHERE guild_id=?", (interaction.guild_id,), "all")
        if not rows:
            await interaction.response.send_message("There are no active tickets right now.", ephemeral=True)
            return
        ticket_count = len(rows)  # type: ignore[arg-type]
        await interaction.response.send_message(
            f"There are currently **{ticket_count}** open ticket(s). Select one to view details.",
            view=ActiveTicketsView(rows, interaction.guild),  # type: ignore[arg-type,union-attr]
            ephemeral=True,
        )

    @app_commands.command(name="reset_counter", description="Unblock a user stuck with an existing ticket entry")
    @app_commands.describe(user="The user to reset")
    @app_commands.default_permissions(manage_guild=True)
    async def reset_counter(self, interaction: discord.Interaction, user: discord.Member) -> None:
        if not is_mod_interaction(interaction):
            await interaction.response.send_message("You don't have permission to use this command.", ephemeral=True)
            return
        ticket = await run_query("SELECT channel_id FROM active_tickets WHERE user_id=? AND guild_id=?", (user.id, interaction.guild_id), "one")
        await run_query("DELETE FROM active_tickets WHERE user_id=? AND guild_id=?", (user.id, interaction.guild_id))
        msg = f"Ticket entry for {user.mention} has been cleared."
        if ticket:
            channel = interaction.guild.get_channel(ticket[0])  # type: ignore[union-attr,index]
            if channel:
                msg += f"\n> Note: The channel {channel.mention} still exists and must be deleted manually."
        await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name="rename_ticket", description="Rename the current ticket channel")
    @app_commands.describe(name="New name for this ticket channel")
    @app_commands.default_permissions(manage_guild=True)
    async def rename_ticket(self, interaction: discord.Interaction, name: str) -> None:
        if not is_mod_interaction(interaction):
            await interaction.response.send_message("You don't have permission to use this command.", ephemeral=True)
            return
        ticket = await run_query("SELECT user_id FROM active_tickets WHERE channel_id=?", (interaction.channel_id,), "one")
        if not ticket:
            await interaction.response.send_message("This command can only be used inside a ticket channel.", ephemeral=True)
            return
        await interaction.channel.edit(name=name)  # type: ignore[union-attr]
        await interaction.response.send_message(f"Ticket renamed to **{name}**.", ephemeral=True)

    @app_commands.command(name="add_user", description="Add a member to the current ticket")
    @app_commands.describe(member="The member to add to this ticket")
    @app_commands.default_permissions(manage_guild=True)
    async def add_user(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not is_mod_interaction(interaction):
            await interaction.response.send_message("You don't have permission to use this command.", ephemeral=True)
            return
        ticket = await run_query("SELECT user_id FROM active_tickets WHERE channel_id=?", (interaction.channel_id,), "one")
        if not ticket:
            await interaction.response.send_message("This command can only be used inside a ticket channel.", ephemeral=True)
            return
        await interaction.channel.set_permissions(member, read_messages=True, send_messages=True, attach_files=True, read_message_history=True, add_reactions=True)  # type: ignore[union-attr]
        await interaction.response.send_message(f"➕ **{interaction.user.name}** added {member.mention} to this ticket.", ephemeral=False)

    @app_commands.command(name="remove_user", description="Remove a member from the current ticket")
    @app_commands.describe(member="The member to remove from this ticket")
    @app_commands.default_permissions(manage_guild=True)
    async def remove_user(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not is_mod_interaction(interaction):
            await interaction.response.send_message("You don't have permission to use this command.", ephemeral=True)
            return
        ticket = await run_query("SELECT user_id FROM active_tickets WHERE channel_id=?", (interaction.channel_id,), "one")
        if not ticket:
            await interaction.response.send_message("This command can only be used inside a ticket channel.", ephemeral=True)
            return
        if member.id == ticket[0]:  # type: ignore[index]
            await interaction.response.send_message("You cannot remove the ticket owner.", ephemeral=True)
            return
        await interaction.channel.set_permissions(member, overwrite=None)  # type: ignore[union-attr]
        await interaction.response.send_message(f"➖ **{interaction.user.name}** removed {member.mention} from this ticket.", ephemeral=False)

    @commands.command(name="close")
    async def close_prefix(self, ctx: commands.Context, *, reason: str = "No reason provided") -> None:
        if not ctx.guild:
            return
        if not is_mod_member(ctx.author):  # type: ignore[arg-type]
            await ctx.message.delete()
            return
        ticket = await run_query("SELECT user_id FROM active_tickets WHERE channel_id=?", (ctx.channel.id,), "one")
        if not ticket:
            return
        await ctx.message.delete()
        await close_ticket_final(self.bot, ctx.channel, ctx.author, reason)  # type: ignore[arg-type]


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TicketCog(bot))
