import asyncio

import discord

from utils.config import GUILD_ID, UNVERIFIED_ROLE, VERIFIED_ROLE
from utils.helpers import log, setup_logging
from utils.secrets import DISCORD_TOKEN

VERIFY_CHANNEL = 1462196458596995133


def build_client() -> discord.Client:
    intents         = discord.Intents.default()
    intents.members = True
    return discord.Client(intents=intents)


def needs_cleanup(member: discord.Member) -> bool:
    if member.bot:
        return False
    role_ids = {role.id for role in member.roles}
    return VERIFIED_ROLE in role_ids and UNVERIFIED_ROLE in role_ids


async def notify(member: discord.Member, guild_name: str) -> None:
    try:
        await member.send(
            f"Hey {member.mention}, you're not verified yet in **{guild_name}**.\n"
            f"Please head to <#{VERIFY_CHANNEL}> to get verified."
        )
    except Exception as error:
        log.error(f"[Cleanup] DM failed for {member.id}: {error}")


async def cleanup(guild: discord.Guild, verified: discord.Role) -> int:
    fixed = 0
    for member in list(guild.members):
        if not needs_cleanup(member):
            continue
        try:
            await member.remove_roles(verified)
        except Exception as error:
            log.error(f"[Cleanup] role removal failed for {member.id}: {error}")
            continue
        fixed += 1
        log.info(f"[Cleanup] removed verified from {member} ({member.id})")
        await notify(member, guild.name)
    return fixed


async def main() -> None:
    setup_logging()
    client = build_client()

    @client.event
    async def on_ready() -> None:
        log.info(f"[Cleanup] logged in as {client.user}")
        guild = client.get_guild(GUILD_ID)
        if not guild:
            log.error("[Cleanup] guild not found")
            await client.close()
            return

        verified   = guild.get_role(VERIFIED_ROLE)
        unverified = guild.get_role(UNVERIFIED_ROLE)
        if not verified or not unverified:
            log.error("[Cleanup] roles not found")
            await client.close()
            return

        fixed = await cleanup(guild, verified)
        log.info(f"[Cleanup] done — fixed {fixed} member(s)")
        await client.close()

    await client.start(DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
