import asyncio

import discord

from utils.config import GUILD_ID, VERIFIED_ROLE, UNVERIFIED_ROLE
from utils.secrets import DISCORD_TOKEN

VERIFY_CHANNEL = 1462196458596995133


async def main() -> None:
    intents         = discord.Intents.default()
    intents.members = True
    client          = discord.Client(intents=intents)

    @client.event
    async def on_ready() -> None:
        print(f"[Cleanup] logged in as {client.user}")
        guild = client.get_guild(GUILD_ID)
        if not guild:
            print("[Cleanup] guild not found")
            await client.close()
            return

        verified   = guild.get_role(VERIFIED_ROLE)
        unverified = guild.get_role(UNVERIFIED_ROLE)
        if not verified or not unverified:
            print("[Cleanup] roles not found")
            await client.close()
            return

        fixed = 0
        for member in list(guild.members):
            if member.bot:
                continue
            role_ids = {r.id for r in member.roles}
            if VERIFIED_ROLE in role_ids and UNVERIFIED_ROLE in role_ids:
                try:
                    await member.remove_roles(verified)
                    fixed += 1
                    print(f"[Cleanup] removed verified from {member} ({member.id})")
                except Exception as e:
                    print(f"[Cleanup] role removal failed for {member.id}: {e}")
                    continue

                try:
                    await member.send(
                        f"Hey {member.mention}, you're not verified yet in **{guild.name}**.\n"
                        f"Please head to <#{VERIFY_CHANNEL}> to get verified."
                    )
                except Exception as e:
                    print(f"[Cleanup] DM failed for {member.id}: {e}")

        print(f"[Cleanup] done — fixed {fixed} member(s)")
        await client.close()

    await client.start(DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
