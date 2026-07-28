import asyncio
import io
import os

import discord
from discord.ext import commands

from utils import kick, webhook_bus
from utils.config import (
    GENERAL_CHAT,
    KICK_AUTHOR_ICON_URL,
    KICK_EVENT_LOG,
    KICK_NOTIS,
    KICK_USERNAME,
    KICK_WEBHOOK_URL,
    LIVE_GIF_PATH,
    VERIFIED_ROLE,
)
from utils.helpers import log, make_embed, quiet

KICK_STREAM_URL = f"https://kick.com/{KICK_USERNAME}"

KICK_GREEN    = 0x53FC18
DEFAULT_TITLE = "Untitled Stream"
GIF_FILENAME  = "livegif.mp4"

SUBSCRIBE_DELAY = 10


def _read_file(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


def live_embed(title: str, thumbnail: str | None) -> discord.Embed:
    embed = make_embed(
        title=title,
        url=KICK_STREAM_URL,
        color=KICK_GREEN,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_author(
        name=f"{KICK_USERNAME} is now live on Kick!",
        url=KICK_STREAM_URL,
        icon_url=KICK_AUTHOR_ICON_URL,
    )
    embed.add_field(name="Playing", value="Slots & Casino", inline=False)
    if thumbnail:
        embed.set_image(url=thumbnail)
    return embed


def watch_view() -> discord.ui.View:
    view = discord.ui.View()
    view.add_item(discord.ui.Button(
        label="Watch Stream", style=discord.ButtonStyle.link, url=KICK_STREAM_URL
    ))
    return view


def event_title(payload: dict) -> str:
    return payload.get("title") or payload.get("session_title") or DEFAULT_TITLE


def event_stream_id(payload: dict) -> str:
    for key in ("id", "livestream_id", "started_at"):
        value = payload.get(key)
        if value:
            return str(value)
    return ""


def event_thumbnail(payload: dict) -> str | None:
    thumbnail = payload.get("thumbnail")
    if isinstance(thumbnail, dict):
        return thumbnail.get("url")
    return thumbnail if isinstance(thumbnail, str) else None


class KickLiveCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot     = bot
        self.is_live = False
        self.live_gif_message: discord.Message | None = None
        self.last_stream_id: str | None = None

    async def cog_load(self) -> None:
        webhook_bus.register(self.handle_event, asyncio.get_running_loop())
        self._setup_task = asyncio.create_task(self.ensure_subscription())

    async def cog_unload(self) -> None:
        webhook_bus.clear()
        task = getattr(self, "_setup_task", None)
        if task:
            task.cancel()

    async def ensure_subscription(self) -> None:
        await self.bot.wait_until_ready()
        await asyncio.sleep(SUBSCRIBE_DELAY)
        if not kick.configured():
            log.warning("[Kick] ✗ KICK_CLIENT_ID / KICK_CLIENT_SECRET not set — webhook disabled")
            return
        ok = await asyncio.to_thread(kick.ensure_subscription, KICK_USERNAME)
        if ok:
            log.info(f"[Kick] ✔ webhook ready at {KICK_WEBHOOK_URL}")
        else:
            log.error("[Kick] ✗ could not create event subscription")

    async def send_to(self, channel_id: int, **kwargs) -> discord.Message | None:
        channel = self.bot.get_channel(channel_id)
        if not channel:
            return None
        return await channel.send(**kwargs)  # type: ignore[union-attr]

    async def post_live_gif(self) -> None:
        if not os.path.isfile(LIVE_GIF_PATH):
            return
        video = await asyncio.to_thread(_read_file, LIVE_GIF_PATH)
        self.live_gif_message = await self.send_to(
            GENERAL_CHAT,
            content=f"<@&{VERIFIED_ROLE}>",
            file=discord.File(fp=io.BytesIO(video), filename=GIF_FILENAME),
        )

    async def announce_live(self, title: str, thumbnail: str | None, stream_id: str) -> None:
        await self.send_to(
            KICK_NOTIS,
            content=f"<@&{VERIFIED_ROLE}> **{KICK_USERNAME}** is now live!! 🚨",
            embed=live_embed(title, thumbnail),
            view=watch_view(),
        )
        await self.post_live_gif()
        await self.send_to(
            KICK_EVENT_LOG, content=f"🟢 Stream started: **{title}** (id={stream_id})"
        )

    async def announce_offline(self) -> None:
        if self.live_gif_message:
            try:
                await self.live_gif_message.delete()
            except (discord.NotFound, discord.Forbidden):
                pass
            finally:
                self.live_gif_message = None
        await self.send_to(KICK_EVENT_LOG, content="🔴 Stream ended.")

    async def set_presence(self, live: bool) -> None:
        with quiet("update presence"):
            activity = (
                discord.Streaming(name="Live on Kick!", url=KICK_STREAM_URL) if live else None
            )
            await self.bot.change_presence(activity=activity, status=discord.Status.online)

    async def handle_event(self, event_type: str, payload: dict) -> None:
        if event_type and event_type != kick.LIVESTREAM_EVENT:
            return
        try:
            if payload.get("is_live"):
                await self.go_live(payload)
            else:
                await self.go_offline()
        except Exception as error:
            log.error(f"Kick webhook handling failed: {error}")

    async def go_live(self, payload: dict) -> None:
        stream_id = event_stream_id(payload)
        if self.is_live and stream_id and stream_id == self.last_stream_id:
            return
        self.is_live        = True
        self.last_stream_id = stream_id
        await self.announce_live(event_title(payload), event_thumbnail(payload), stream_id)
        await self.set_presence(True)

    async def go_offline(self) -> None:
        if not self.is_live:
            return
        self.is_live = False
        await self.announce_offline()
        await self.set_presence(False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(KickLiveCog(bot))
