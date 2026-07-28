import asyncio
import logging
from contextlib import contextmanager
from typing import Iterator

import discord

from utils.config import ADMIN_USER_IDS, FOOTER_TEXT, GUILD_ID, MOD_ROLES
from utils.db import Database, run_db_query

__all__ = [
    "Database",
    "run_db_query",
    "log",
    "setup_logging",
    "quiet",
    "in_home_guild",
    "home_guild",
    "is_mod_member",
    "is_mod_interaction",
    "make_embed",
    "auto_delete",
    "ephemeral_send",
    "resolve_channel",
    "resolve_message",
    "resolve_user_name",
]

AUTO_DELETE_DELAY = 15
EPHEMERAL_DELAY   = 7

log = logging.getLogger("bearbot")


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, format="%(message)s")
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    logging.getLogger("waitress").setLevel(logging.WARNING)


@contextmanager
def quiet(action: str = "") -> Iterator[None]:
    try:
        yield
    except Exception as error:
        if action:
            log.debug(f"{action} failed: {error}")


def in_home_guild(source) -> bool:
    if source is None:
        return False
    guild_id = getattr(source, "guild_id", None)
    if guild_id is None:
        guild = getattr(source, "guild", source)
        guild_id = getattr(guild, "id", None)
    return guild_id == GUILD_ID


def home_guild(bot: discord.Client) -> discord.Guild | None:
    return bot.get_guild(GUILD_ID)


def is_mod_member(member: discord.Member) -> bool:
    if member.guild_permissions.administrator:
        return True
    if member.id in ADMIN_USER_IDS:
        return True
    return bool({role.id for role in member.roles} & set(MOD_ROLES))


def is_mod_interaction(interaction: discord.Interaction) -> bool:
    return isinstance(interaction.user, discord.Member) and is_mod_member(interaction.user)


def make_embed(**kwargs) -> discord.Embed:
    embed = discord.Embed(**kwargs)
    embed.set_footer(text=FOOTER_TEXT)
    return embed


async def auto_delete(message: discord.Message, delay: int = AUTO_DELETE_DELAY) -> None:
    await asyncio.sleep(delay)
    with quiet("auto delete"):
        await message.delete()


async def ephemeral_send(
    interaction: discord.Interaction, content: str, delay: int = EPHEMERAL_DELAY
) -> None:
    with quiet("ephemeral send"):
        if interaction.response.is_done():
            message = await interaction.followup.send(content, ephemeral=True)
        else:
            await interaction.response.send_message(content, ephemeral=True)
            message = await interaction.original_response()
        if delay and message is not None:
            await asyncio.sleep(delay)
            with quiet("ephemeral cleanup"):
                await message.delete()


async def resolve_channel(bot: discord.Client, channel_id: int):
    return bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)


async def resolve_message(bot: discord.Client, channel_id: int, message_id: int) -> discord.Message:
    channel = await resolve_channel(bot, channel_id)
    return await channel.fetch_message(message_id)  # type: ignore[union-attr]


async def resolve_user_name(bot: discord.Client, user_id: int) -> str:
    user = bot.get_user(user_id)
    if user is None:
        with quiet("fetch user"):
            user = await bot.fetch_user(user_id)
    return user.name if user else f"Unknown ({user_id})"
