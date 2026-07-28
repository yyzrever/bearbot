import asyncio

import discord
from discord.ext import commands

from utils.helpers import auto_delete, in_home_guild, is_mod_member, quiet

MIN_AMOUNT        = 1
MAX_AMOUNT        = 500
HISTORY_LIMIT     = 500
BULK_DELETE_LIMIT = 100
DELETE_COOLDOWN = 0.5
DM_PURGE_DELAY  = 60
CONFIRM_DELAY   = 5

USAGE_ANY  = "❌ Usage: `!purge <amount>` or `!purge @user <amount>`."
USAGE_USER = "❌ Usage: `!purge @user <amount>`."


class PurgeCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.command(name="purge")
    async def purge(self, ctx: commands.Context, *args: str):
        if isinstance(ctx.channel, discord.DMChannel):
            return await self.purge_dm(ctx)
        if not in_home_guild(ctx.guild):
            return

        with quiet("delete purge command"):
            await ctx.message.delete()

        if not is_mod_member(ctx.author):  # type: ignore[arg-type]
            return

        target, amount, error = self.parse_arguments(ctx, args)
        if error:
            return await auto_delete(await ctx.send(error))
        if amount is None or not MIN_AMOUNT <= amount <= MAX_AMOUNT:
            return await auto_delete(
                await ctx.send(f"❌ Amount must be between {MIN_AMOUNT} and {MAX_AMOUNT}.")
            )

        if target:
            removed = await self.purge_user(ctx, target, amount)
            reply   = await ctx.send(
                f"🗑️ Deleted **{removed}** message(s) from {target.mention}."
            )
        else:
            deleted = await ctx.channel.purge(limit=amount)  # type: ignore[union-attr]
            reply   = await ctx.send(f"🗑️ Deleted **{len(deleted)}** message(s).")

        await auto_delete(reply)

    def parse_arguments(
        self, ctx: commands.Context, args: tuple[str, ...]
    ) -> tuple[discord.Member | discord.User | None, int | None, str | None]:
        if len(args) == 1:
            try:
                return None, int(args[0]), None
            except ValueError:
                return None, None, USAGE_ANY
        if len(args) == 2:
            if not ctx.message.mentions:
                return None, None, USAGE_USER
            try:
                return ctx.message.mentions[0], int(args[1]), None
            except ValueError:
                return None, None, "❌ Invalid amount."
        return None, None, USAGE_ANY

    async def purge_user(
        self, ctx: commands.Context, target: discord.Member | discord.User, amount: int
    ) -> int:
        matched: list[discord.Message] = []
        async for message in ctx.channel.history(limit=HISTORY_LIMIT):
            if message.author.id == target.id:
                matched.append(message)
            if len(matched) >= amount:
                break

        removed = 0
        for index in range(0, len(matched), BULK_DELETE_LIMIT):
            batch = matched[index:index + BULK_DELETE_LIMIT]
            try:
                await ctx.channel.delete_messages(batch)  # type: ignore[union-attr]
                removed += len(batch)
            except (discord.HTTPException, discord.ClientException):
                for message in batch:
                    with quiet("delete message"):
                        await message.delete()
                        removed += 1
                    await asyncio.sleep(DELETE_COOLDOWN)
        return removed

    async def purge_dm(self, ctx: commands.Context) -> None:
        channel   = ctx.author.dm_channel or await ctx.author.create_dm()
        countdown = await channel.send(
            f"⏳ DM purge starts in **{DM_PURGE_DELAY} seconds**..."
        )
        await asyncio.sleep(DM_PURGE_DELAY)
        with quiet("delete countdown"):
            await countdown.delete()

        deleted = 0
        async for message in channel.history(limit=None):
            if message.author != self.bot.user:
                continue
            with quiet("delete dm message"):
                await message.delete()
                deleted += 1
                await asyncio.sleep(DELETE_COOLDOWN)

        with quiet("dm purge confirmation"):
            confirm = await channel.send(f"✅ Deleted {deleted} messages from your DMs.")
            await asyncio.sleep(CONFIRM_DELAY)
            await confirm.delete()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PurgeCog(bot))
