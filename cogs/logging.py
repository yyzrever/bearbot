import asyncio
import collections
import datetime
import json
import os

import discord
from discord.ext import commands

from utils.config import DATA_DIR, TICKET_CATEGORY, MESSAGE_LOGS
from utils.helpers import make_embed, is_mod_member

IMAGE_EXTS    = ("png", "jpg", "jpeg", "gif", "webp", "mp4", "mov", "webm")
AUDIT_SECONDS = 5
AUDIT_LIMIT   = 5
CACHE_SIZE    = 50_000
IGNORED_FILE  = os.path.join(DATA_DIR, "ignored_log_channels.json")


def _load_ignored() -> set[int]:
    try:
        with open(IGNORED_FILE) as f:
            return set(json.load(f))
    except (FileNotFoundError, json.JSONDecodeError):
        return set()


def _save_ignored(channel_ids: set[int]) -> None:
    os.makedirs(os.path.dirname(IGNORED_FILE), exist_ok=True)
    with open(IGNORED_FILE, "w") as f:
        json.dump(list(channel_ids), f)


async def _deleted_by(
    guild: discord.Guild,
    channel: discord.abc.GuildChannel,
    author: discord.Member,
) -> tuple[discord.Member | None, bool]:
    for attempt in range(3):
        await asyncio.sleep(1.5 * (attempt + 1))
        try:
            after = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=AUDIT_SECONDS)
            async for entry in guild.audit_logs(
                action=discord.AuditLogAction.message_delete, after=after, limit=AUDIT_LIMIT
            ):
                if entry.extra.channel.id != channel.id:  # type: ignore[union-attr]
                    continue
                if entry.target.id != author.id:  # type: ignore[union-attr]
                    continue
                if entry.user.id == author.id:  # type: ignore[union-attr]
                    return None, False
                try:
                    deleter = guild.get_member(entry.user.id) or await guild.fetch_member(entry.user.id)  # type: ignore[union-attr]
                    if deleter.bot:
                        return None, True
                    if is_mod_member(deleter):
                        return deleter, False
                    return None, False
                except (discord.NotFound, discord.HTTPException):
                    return None, False
        except discord.HTTPException:
            continue
        except Exception:
            return None, False
    return None, False


def _extract_gif_urls(embeds: list[discord.Embed]) -> list[str]:
    urls: list[str] = []
    for e in embeds:
        if e.type == "gifv":
            if e.thumbnail and e.thumbnail.url:
                urls.append(e.thumbnail.url)
            elif e.url:
                urls.append(e.url)
        elif e.type == "image" and e.url:
            urls.append(e.url)
    return urls


class MessageLogsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot                = bot
        self._purge_ids: set[int]        = set()
        self._msg_cache: collections.OrderedDict[int, discord.Message] = collections.OrderedDict()
        self._ignored_channels: set[int] = _load_ignored()

    def _cache(self, message: discord.Message) -> None:
        self._msg_cache[message.id] = message
        while len(self._msg_cache) > CACHE_SIZE:
            self._msg_cache.popitem(last=False)

    @commands.command(name="ignorelogging")
    async def ignore_logging(self, ctx: commands.Context) -> None:
        if not is_mod_member(ctx.author):  # type: ignore[arg-type]
            return
        if ctx.channel.id in self._ignored_channels:
            await ctx.send(embed=make_embed(title="Already Ignored", color=0xFAA61A))
            return
        self._ignored_channels.add(ctx.channel.id)
        _save_ignored(self._ignored_channels)
        await ctx.send(embed=make_embed(
            title="Logging Disabled",
            description=f"Logging disabled for {ctx.channel.mention}.",  # type: ignore[union-attr]
            color=0xED4245,
        ))

    @commands.command(name="unignorelogging")
    async def unignore_logging(self, ctx: commands.Context) -> None:
        if not is_mod_member(ctx.author):  # type: ignore[arg-type]
            return
        if ctx.channel.id not in self._ignored_channels:
            await ctx.send(embed=make_embed(title="Not Ignored", color=0xFAA61A))
            return
        self._ignored_channels.discard(ctx.channel.id)
        _save_ignored(self._ignored_channels)
        await ctx.send(embed=make_embed(
            title="Logging Enabled",
            description=f"Logging re-enabled for {ctx.channel.mention}.",  # type: ignore[union-attr]
            color=0x57F287,
        ))

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild and not message.author.bot:
            self._cache(message)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if after.guild and not after.author.bot:
            self._cache(after)
        if not after.guild or after.author.bot:
            return
        if after.channel.category_id == TICKET_CATEGORY:  # type: ignore[union-attr]
            return
        if after.channel.id in self._ignored_channels:
            return
        if before.content == after.content:
            return

        log_ch = self.bot.get_channel(MESSAGE_LOGS)
        if not log_ch:
            return

        embed = make_embed(
            title="✏️ Message Edited",
            description=f"By {after.author.mention} in {after.channel.mention}",  # type: ignore[union-attr]
            color=0xFAA61A,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.set_author(name=str(after.author), icon_url=after.author.display_avatar.url)
        embed.add_field(name="Before", value=(before.content or "")[:1024] or "*(empty)*", inline=False)
        embed.add_field(name="After",  value=(after.content  or "")[:1024] or "*(empty)*", inline=False)
        embed.add_field(name="Sent",   value=f"<t:{int(after.created_at.timestamp())}:f>", inline=False)
        try:
            await log_ch.send(embed=embed)  # type: ignore[union-attr]
        except discord.Forbidden:
            pass

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        self._purge_ids.update(payload.message_ids)
        await asyncio.sleep(10)
        self._purge_ids.difference_update(payload.message_ids)

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message) -> None:
        if not message.guild or message.author.bot:
            return
        if message.channel.category_id == TICKET_CATEGORY:  # type: ignore[union-attr]
            return
        if message.channel.id in self._ignored_channels:
            return
        if message.id in self._purge_ids:
            return

        prefix = self.bot.command_prefix
        if callable(prefix):
            prefix = await discord.utils.maybe_coroutine(prefix, self.bot, message)
        prefixes = (prefix,) if isinstance(prefix, str) else tuple(prefix)
        if message.content and message.content.startswith(prefixes):
            return

        deleter, suppress = await _deleted_by(message.guild, message.channel, message.author)  # type: ignore[arg-type]
        if suppress:
            return

        log_ch = self.bot.get_channel(MESSAGE_LOGS)
        if not log_ch:
            return

        cached  = self._msg_cache.pop(message.id, message)
        content = (cached.content or "")[:1024]

        embed = make_embed(
            title="🗑️ Message Deleted",
            description=f"In {message.channel.mention}",  # type: ignore[union-attr]
            color=0xED4245,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.set_author(name=str(message.author), icon_url=message.author.display_avatar.url)

        if content:
            embed.add_field(
                name="Message",
                value=f"{content}\n\n-# Sent <t:{int(message.created_at.timestamp())}:f>",
                inline=False,
            )
        else:
            embed.add_field(name="Sent", value=f"<t:{int(message.created_at.timestamp())}:f>", inline=False)

        embed.add_field(name="Sent by", value=message.author.mention, inline=True)
        if deleter:
            embed.add_field(name="Deleted by", value=deleter.mention, inline=True)

        if cached.stickers:
            embed.add_field(name="Stickers", value=", ".join(s.name for s in cached.stickers)[:1024], inline=False)

        gif_urls = _extract_gif_urls(cached.embeds)
        images   = [a for a in cached.attachments if a.filename.rsplit(".", 1)[-1].lower() in IMAGE_EXTS]
        non_imgs = [a for a in cached.attachments if a.filename.rsplit(".", 1)[-1].lower() not in IMAGE_EXTS]

        if non_imgs:
            embed.add_field(
                name=f"Attachments ({len(non_imgs)})",
                value="\n".join(f"📎 {a.filename}" for a in non_imgs)[:1024],
                inline=False,
            )

        first_url = images[0].url if images else (gif_urls[0] if gif_urls else None)
        if first_url:
            embed.set_image(url=first_url)

        try:
            await log_ch.send(embed=embed)  # type: ignore[union-attr]
            for img in images[1:]:
                extra = discord.Embed(color=0xED4245)
                extra.set_image(url=img.url)
                await log_ch.send(embed=extra)  # type: ignore[union-attr]
            start = 1 if (not images and gif_urls) else 0
            for url in gif_urls[start:]:
                extra = discord.Embed(color=0xED4245)
                extra.set_image(url=url)
                await log_ch.send(embed=extra)  # type: ignore[union-attr]
        except discord.Forbidden:
            pass


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MessageLogsCog(bot))
