import asyncio

import discord
from discord.ext import commands

from utils.helpers import is_mod_member, auto_delete


class PurgeCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.command(name="purge")
    async def purge(self, ctx: commands.Context, *args: str):
        if isinstance(ctx.channel, discord.DMChannel):
            return await self._dm_purge(ctx)

        if not is_mod_member(ctx.author):  # type: ignore[arg-type]
            try:
                await ctx.message.delete()
            except Exception:
                pass
            return

        try:
            await ctx.message.delete()
        except Exception:
            pass

        target_user: discord.Member | discord.User | None = None
        amount: int | None = None

        if len(args) == 1:
            try:
                amount = int(args[0])
            except ValueError:
                reply = await ctx.send("❌ Usage: `!purge <amount>` or `!purge @user <amount>`.")
                return await auto_delete(reply)
        elif len(args) == 2:
            if ctx.message.mentions:
                target_user = ctx.message.mentions[0]
                try:
                    amount = int(args[1])
                except ValueError:
                    reply = await ctx.send("❌ Invalid amount.")
                    return await auto_delete(reply)
            else:
                reply = await ctx.send("❌ Usage: `!purge @user <amount>`.")
                return await auto_delete(reply)
        else:
            reply = await ctx.send("❌ Usage: `!purge <amount>` or `!purge @user <amount>`.")
            return await auto_delete(reply)

        if not 1 <= amount <= 500:
            reply = await ctx.send("❌ Amount must be between 1 and 500.")
            return await auto_delete(reply)

        if target_user:
            deleted: list[discord.Message] = []
            async for message in ctx.channel.history(limit=500):
                if message.author.id == target_user.id:
                    deleted.append(message)
                if len(deleted) >= amount:
                    break
            try:
                await ctx.channel.delete_messages(deleted)  # type: ignore[union-attr]
            except discord.HTTPException:
                for msg in deleted:
                    try:
                        await msg.delete()
                        await asyncio.sleep(0.5)
                    except Exception:
                        pass
            reply = await ctx.send(f"🗑️ Deleted **{len(deleted)}** message(s) from {target_user.mention}.")
        else:
            deleted_list = await ctx.channel.purge(limit=amount)  # type: ignore[union-attr]
            reply = await ctx.send(f"🗑️ Deleted **{len(deleted_list)}** message(s).")

        await auto_delete(reply)

    async def _dm_purge(self, ctx: commands.Context) -> None:
        dm = ctx.author.dm_channel or await ctx.author.create_dm()
        countdown = await dm.send("⏳ DM purge starts in **60 seconds**...")
        await asyncio.sleep(60)
        try:
            await countdown.delete()
        except Exception:
            pass

        deleted = 0
        async for message in dm.history(limit=None):
            if message.author == self.bot.user:
                try:
                    await message.delete()
                    deleted += 1
                    await asyncio.sleep(0.5)
                except Exception:
                    pass

        try:
            confirm = await dm.send(f"✅ Deleted {deleted} messages from your DMs.")
            await asyncio.sleep(5)
            await confirm.delete()
        except Exception:
            pass


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PurgeCog(bot))
