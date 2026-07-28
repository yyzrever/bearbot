import asyncio
import collections
import json
import os
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

import discord
from discord.ext import commands

from utils.config import DATA_DIR, MESSAGE_LOGS, TICKET_CATEGORY
from utils.helpers import in_home_guild, is_mod_member, log, make_embed, quiet

IMAGE_EXTS    = ("png", "jpg", "jpeg", "gif", "webp", "mp4", "mov", "webm")
AUDIT_SECONDS = 5
AUDIT_LIMIT   = 5
AUDIT_RETRIES = 3
AUDIT_BACKOFF = 1.5
CACHE_SIZE    = 50_000
PURGE_WINDOW  = 10
FIELD_LIMIT   = 1024

COLOR_EDIT   = 0xFAA61A
COLOR_DELETE = 0xED4245
COLOR_ENABLE = 0x57F287

IGNORED_FILE = os.path.join(DATA_DIR, "ignored_log_channels.json")


def load_ignored() -> set[int]:
    try:
        with open(IGNORED_FILE) as handle:
            return set(json.load(handle))
    except (FileNotFoundError, json.JSONDecodeError):
        return set()


def save_ignored(channel_ids: set[int]) -> None:
    os.makedirs(os.path.dirname(IGNORED_FILE), exist_ok=True)
    with open(IGNORED_FILE, "w") as handle:
        json.dump(list(channel_ids), handle)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def extension_of(attachment: discord.Attachment) -> str:
    return attachment.filename.rsplit(".", 1)[-1].lower()


def split_attachments(
    attachments: list[discord.Attachment],
) -> tuple[list[discord.Attachment], list[discord.Attachment]]:
    images = [item for item in attachments if extension_of(item) in IMAGE_EXTS]
    others = [item for item in attachments if extension_of(item) not in IMAGE_EXTS]
    return images, others


def extract_gif_urls(embeds: list[discord.Embed]) -> list[str]:
    urls: list[str] = []
    for embed in embeds:
        if embed.type == "gifv":
            if embed.thumbnail and embed.thumbnail.url:
                urls.append(embed.thumbnail.url)
            elif embed.url:
                urls.append(embed.url)
        elif embed.type == "image" and embed.url:
            urls.append(embed.url)
    return urls


class CachedMessage(NamedTuple):
    content: str
    gif_urls: list[str]
    images: list[str]
    others: list[str]
    stickers: list[str]


def snapshot(message: discord.Message) -> CachedMessage:
    images, others = split_attachments(list(message.attachments))
    return CachedMessage(
        content=message.content or "",
        gif_urls=extract_gif_urls(list(message.embeds)),
        images=[item.url for item in images],
        others=[item.filename for item in others],
        stickers=[sticker.name for sticker in message.stickers],
    )


def image_embed(url: str) -> discord.Embed:
    embed = discord.Embed(color=COLOR_DELETE)
    embed.set_image(url=url)
    return embed


def timestamp_field(moment: datetime) -> str:
    return f"<t:{int(moment.timestamp())}:f>"


async def deleted_by(
    guild: discord.Guild,
    channel: discord.abc.GuildChannel,
    author: discord.Member,
) -> tuple[discord.Member | None, bool]:
    for attempt in range(AUDIT_RETRIES):
        await asyncio.sleep(AUDIT_BACKOFF * (attempt + 1))
        try:
            after = now_utc() - timedelta(seconds=AUDIT_SECONDS)
            async for entry in guild.audit_logs(
                action=discord.AuditLogAction.message_delete, after=after, limit=AUDIT_LIMIT
            ):
                extra   = getattr(entry, "extra", None)
                channel_match = getattr(getattr(extra, "channel", None), "id", None)
                target_id     = getattr(entry.target, "id", None)
                actor_id      = getattr(entry.user, "id", None)
                if channel_match != channel.id or target_id != author.id or actor_id is None:
                    continue
                if actor_id == author.id:
                    return None, False
                try:
                    deleter = guild.get_member(actor_id) or await guild.fetch_member(actor_id)
                    if deleter.bot:
                        return None, True
                    return (deleter, False) if is_mod_member(deleter) else (None, False)
                except (discord.NotFound, discord.HTTPException):
                    return None, False
        except (discord.Forbidden, discord.HTTPException) as error:
            log.debug(f"audit log lookup attempt {attempt + 1} failed: {error}")
            continue
    return None, False


class MessageLogsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._purge_ids: set[int] = set()
        self._msg_cache: collections.OrderedDict[int, CachedMessage] = collections.OrderedDict()
        self._ignored_channels: set[int] = load_ignored()

    def cache(self, message: discord.Message) -> None:
        self._msg_cache[message.id] = snapshot(message)
        self._msg_cache.move_to_end(message.id)
        while len(self._msg_cache) > CACHE_SIZE:
            self._msg_cache.popitem(last=False)

    def skip_channel(self, message: discord.Message) -> bool:
        if not in_home_guild(message.guild) or message.author.bot:
            return True
        if message.channel.category_id == TICKET_CATEGORY:  # type: ignore[union-attr]
            return True
        return message.channel.id in self._ignored_channels

    def log_channel(self):
        return self.bot.get_channel(MESSAGE_LOGS)

    async def is_command(self, message: discord.Message) -> bool:
        prefix = self.bot.command_prefix
        if callable(prefix):
            prefix = await discord.utils.maybe_coroutine(prefix, self.bot, message)
        prefixes = (prefix,) if isinstance(prefix, str) else tuple(prefix)
        return bool(message.content and message.content.startswith(prefixes))

    @commands.command(name="ignorelogging")
    async def ignore_logging(self, ctx: commands.Context) -> None:
        if not in_home_guild(ctx.guild) or not is_mod_member(ctx.author):  # type: ignore[arg-type]
            return
        if ctx.channel.id in self._ignored_channels:
            await ctx.send(embed=make_embed(title="Already Ignored", color=COLOR_EDIT))
            return
        self._ignored_channels.add(ctx.channel.id)
        save_ignored(self._ignored_channels)
        await ctx.send(embed=make_embed(
            title="Logging Disabled",
            description=f"Logging disabled for {ctx.channel.mention}.",  # type: ignore[union-attr]
            color=COLOR_DELETE,
        ))

    @commands.command(name="unignorelogging")
    async def unignore_logging(self, ctx: commands.Context) -> None:
        if not in_home_guild(ctx.guild) or not is_mod_member(ctx.author):  # type: ignore[arg-type]
            return
        if ctx.channel.id not in self._ignored_channels:
            await ctx.send(embed=make_embed(title="Not Ignored", color=COLOR_EDIT))
            return
        self._ignored_channels.discard(ctx.channel.id)
        save_ignored(self._ignored_channels)
        await ctx.send(embed=make_embed(
            title="Logging Enabled",
            description=f"Logging re-enabled for {ctx.channel.mention}.",  # type: ignore[union-attr]
            color=COLOR_ENABLE,
        ))

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if in_home_guild(message.guild) and not message.author.bot:
            self.cache(message)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if in_home_guild(after.guild) and not after.author.bot:
            self.cache(after)
        if self.skip_channel(after) or before.content == after.content:
            return

        channel = self.log_channel()
        if not channel:
            return

        embed = make_embed(
            title="✏️ Message Edited",
            description=f"By {after.author.mention} in {after.channel.mention}",  # type: ignore[union-attr]
            color=COLOR_EDIT,
            timestamp=now_utc(),
        )
        embed.set_author(name=str(after.author), icon_url=after.author.display_avatar.url)
        embed.add_field(
            name="Before", value=(before.content or "")[:FIELD_LIMIT] or "*(empty)*", inline=False
        )
        embed.add_field(
            name="After", value=(after.content or "")[:FIELD_LIMIT] or "*(empty)*", inline=False
        )
        embed.add_field(name="Sent", value=timestamp_field(after.created_at), inline=False)
        with quiet("send edit log"):
            await channel.send(embed=embed)  # type: ignore[union-attr]

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(
        self, payload: discord.RawBulkMessageDeleteEvent
    ) -> None:
        if not in_home_guild(payload):
            return
        self._purge_ids.update(payload.message_ids)
        await asyncio.sleep(PURGE_WINDOW)
        self._purge_ids.difference_update(payload.message_ids)

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message) -> None:
        if self.skip_channel(message) or message.id in self._purge_ids:
            return
        if await self.is_command(message):
            return

        deleter, suppress = await deleted_by(
            message.guild, message.channel, message.author  # type: ignore[arg-type]
        )
        if suppress:
            return

        channel = self.log_channel()
        if not channel:
            return

        cached   = self._msg_cache.pop(message.id, None) or snapshot(message)
        content  = cached.content[:FIELD_LIMIT]
        gif_urls = cached.gif_urls
        images, others = cached.images, cached.others

        embed = make_embed(
            title="🗑️ Message Deleted",
            description=f"In {message.channel.mention}",  # type: ignore[union-attr]
            color=COLOR_DELETE,
            timestamp=now_utc(),
        )
        embed.set_author(name=str(message.author), icon_url=message.author.display_avatar.url)

        if content:
            embed.add_field(
                name="Message",
                value=f"{content}\n\n-# Sent {timestamp_field(message.created_at)}",
                inline=False,
            )
        else:
            embed.add_field(
                name="Sent", value=timestamp_field(message.created_at), inline=False
            )

        embed.add_field(name="Sent by", value=message.author.mention, inline=True)
        if deleter:
            embed.add_field(name="Deleted by", value=deleter.mention, inline=True)

        if cached.stickers:
            embed.add_field(
                name="Stickers",
                value=", ".join(cached.stickers)[:FIELD_LIMIT],
                inline=False,
            )

        if others:
            embed.add_field(
                name=f"Attachments ({len(others)})",
                value="\n".join(f"📎 {filename}" for filename in others)[:FIELD_LIMIT],
                inline=False,
            )

        first_url = images[0] if images else (gif_urls[0] if gif_urls else None)
        if first_url:
            embed.set_image(url=first_url)

        with quiet("send delete log"):
            await channel.send(embed=embed)  # type: ignore[union-attr]
            for image_url in images[1:]:
                await channel.send(embed=image_embed(image_url))  # type: ignore[union-attr]
            start = 1 if (not images and gif_urls) else 0
            for url in gif_urls[start:]:
                await channel.send(embed=image_embed(url))  # type: ignore[union-attr]


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MessageLogsCog(bot))
