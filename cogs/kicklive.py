import asyncio
import os
import datetime
import io
import random

import discord
from discord.ext import commands, tasks
from curl_cffi import requests as curl_requests

from utils.config import (
    KICK_NOTIS, VERIFIED_ROLE, GENERAL_CHAT, KICK_EVENT_LOG,
    KICK_USERNAME, KICK_AUTHOR_ICON_URL, LIVE_GIF_PATH,
    FOOTER_TEXT,
)

KICK_API_URL    = f"https://kick.com/api/v2/channels/{KICK_USERNAME}"
KICK_STREAM_URL = f"https://kick.com/{KICK_USERNAME}"
CHECK_INTERVAL  = 30
IMPERSONATE     = ["chrome124", "chrome131", "chrome120"]

_session_pool: dict[str, curl_requests.Session] = {}


def _get_session() -> curl_requests.Session:
    profile = random.choice(IMPERSONATE)
    if profile not in _session_pool:
        _session_pool[profile] = curl_requests.Session(impersonate=profile)  # type: ignore[arg-type]
    return _session_pool[profile]


def _fetch_channel() -> dict | None:
    headers = {
        "Accept":          "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer":         f"https://kick.com/{KICK_USERNAME}",
        "User-Agent":      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
    }
    try:
        resp = _get_session().get(KICK_API_URL, headers=headers, timeout=15)
        if resp.status_code == 200 and "application/json" in resp.headers.get("content-type", ""):
            return resp.json()
    except Exception as e:
        print(f"fetch_channel error: {e}")
    return None


class KickLiveCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot               = bot
        self.is_live           = False
        self.live_gif_message: discord.Message | None = None
        self.last_stream_id: int | None = None

    async def cog_load(self) -> None:
        self.check_live.start()

    async def cog_unload(self) -> None:
        self.check_live.cancel()

    @tasks.loop(seconds=CHECK_INTERVAL)
    async def check_live(self) -> None:
        try:
            loop = asyncio.get_running_loop()
            data = await loop.run_in_executor(None, _fetch_channel)
            if data is None:
                return

            livestream = data.get("livestream")

            if livestream and not self.is_live:
                stream_id = livestream.get("id")
                if stream_id == self.last_stream_id:
                    self.is_live = True
                    return

                self.is_live        = True
                self.last_stream_id = stream_id

                title     = livestream.get("session_title") or "Untitled Stream"
                thumbnail = (livestream.get("thumbnail") or {}).get("url", "")

                embed = discord.Embed(
                    title=title,
                    url=KICK_STREAM_URL,
                    color=0x53FC18,
                    timestamp=datetime.datetime.utcnow(),
                )
                embed.set_author(name=f"{KICK_USERNAME} is now live on Kick!", url=KICK_STREAM_URL, icon_url=KICK_AUTHOR_ICON_URL)
                embed.add_field(name="Playing", value="Slots & Casino", inline=False)
                if thumbnail:
                    embed.set_image(url=thumbnail)
                embed.set_footer(text=FOOTER_TEXT)

                view = discord.ui.View()
                view.add_item(discord.ui.Button(label="Watch Stream", style=discord.ButtonStyle.link, url=KICK_STREAM_URL))

                notis_ch = self.bot.get_channel(KICK_NOTIS)
                if notis_ch:
                    await notis_ch.send(  # type: ignore[union-attr]
                        content=f"<@&{VERIFIED_ROLE}> **{KICK_USERNAME}** is now live!! 🚨",
                        embed=embed,
                        view=view,
                    )

                general_ch = self.bot.get_channel(GENERAL_CHAT)
                if general_ch and os.path.exists(LIVE_GIF_PATH):
                    video_bytes = await loop.run_in_executor(None, lambda: open(LIVE_GIF_PATH, "rb").read())
                    self.live_gif_message = await general_ch.send(  # type: ignore[union-attr]
                        content=f"<@&{VERIFIED_ROLE}>",
                        file=discord.File(fp=io.BytesIO(video_bytes), filename="livegif.mp4"),
                    )

                event_ch = self.bot.get_channel(KICK_EVENT_LOG)
                if event_ch:
                    await event_ch.send(  # type: ignore[union-attr]
                        f"🟢 Stream started: **{title}** (id={stream_id})"
                    )

            elif not livestream and self.is_live:
                self.is_live = False
                if self.live_gif_message:
                    try:
                        await self.live_gif_message.delete()
                    except (discord.NotFound, discord.Forbidden):
                        pass
                    finally:
                        self.live_gif_message = None

                event_ch = self.bot.get_channel(KICK_EVENT_LOG)
                if event_ch:
                    await event_ch.send("🔴 Stream ended.")  # type: ignore[union-attr]

        except Exception as e:
            print(f"check_live error: {e}")

    @check_live.before_loop
    async def before_check(self) -> None:
        await self.bot.wait_until_ready()
        await asyncio.sleep(10)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(KickLiveCog(bot))
