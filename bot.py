import json
import os
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import tasks

TOKEN = os.environ["DISCORD_TOKEN"]
CONFIG_FILE = Path(
    os.environ.get("CONFIG_PATH") or ("/data/vouch_config.json" if Path("/data").is_dir() else "vouch_config.json")
)
DEFAULT_AUTHOR_ID = int(os.environ["AUTHOR_ID"]) if os.environ.get("AUTHOR_ID") else None
RENAME_EVERY_MINUTES = 10  # Discord limits channel renames to about 2 per 10 minutes
STATUS_TEXT = "Busy counting"


def load_config():
    if CONFIG_FILE.exists():
        return json.loads(CONFIG_FILE.read_text())
    return {}


def save_config(config):
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(config, indent=2))


def is_forward(message):
    ref = message.reference
    if ref is not None:
        kind = getattr(ref, "type", None)
        if kind is not None and str(getattr(kind, "name", kind)).lower() == "forward":
            return True
    return bool(getattr(message, "message_snapshots", None))


def passes_filter(message, author_id):
    if author_id is not None and message.author.id != author_id:
        return False
    return is_forward(message)


async def count_forwards(channel, author_id):
    total = 0
    async for message in channel.history(limit=None):
        if passes_filter(message, author_id):
            total += 1
    return total


class VouchBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.guilds = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.config = load_config()
        self.counts = {}
        self.recounted_on_start = False

    async def setup_hook(self):
        await self.tree.sync()
        self.rename_loop.start()

    async def on_ready(self):
        await self.change_presence(
            status=discord.Status.dnd,
            activity=discord.CustomActivity(name=STATUS_TEXT),
        )
        if not self.recounted_on_start:
            self.recounted_on_start = True
            for guild_id, cfg in self.config.items():
                guild = self.get_guild(int(guild_id))
                channel = guild.get_channel(cfg["vouch_channel"]) if guild else None
                if channel is not None:
                    self.counts[guild_id] = await count_forwards(channel, cfg.get("author_id"))
        print(f"Logged in as {self.user} in {len(self.guilds)} servers")
        print(
            "Invite link: https://discord.com/oauth2/authorize"
            f"?client_id={self.user.id}&scope=bot+applications.commands&permissions=19472"
        )

    async def on_guild_remove(self, guild):
        guild_id = str(guild.id)
        self.counts.pop(guild_id, None)
        if self.config.pop(guild_id, None) is not None:
            save_config(self.config)

    async def on_message(self, message):
        if message.guild is None:
            return
        guild_id = str(message.guild.id)
        cfg = self.config.get(guild_id)
        if not cfg or message.channel.id != cfg["vouch_channel"]:
            return
        if passes_filter(message, cfg.get("author_id")):
            self.counts[guild_id] = self.counts.get(guild_id, 0) + 1

    @tasks.loop(minutes=RENAME_EVERY_MINUTES)
    async def rename_loop(self):
        for guild_id, cfg in self.config.items():
            if guild_id not in self.counts:
                continue
            guild = self.get_guild(int(guild_id))
            voice = guild.get_channel(cfg["voice_channel"]) if guild else None
            if voice is None:
                continue
            name = f"Vouches: {self.counts[guild_id]}"
            if voice.name != name:
                try:
                    await voice.edit(name=name)
                except discord.HTTPException as exc:
                    print(f"Rename failed in guild {guild_id}: {exc}")


bot = VouchBot()


@bot.tree.command(name="setup", description="Link a vouch channel to a voice channel and start counting")
@app_commands.describe(
    vouch_channel="Text channel where vouches are forwarded",
    voice_channel="Locked voice channel to rename with the count",
    member="Optional: only count forwards sent by this member (defaults to AUTHOR_ID)",
)
@app_commands.checks.has_permissions(manage_guild=True)
async def setup(
    interaction: discord.Interaction,
    vouch_channel: discord.TextChannel,
    voice_channel: discord.VoiceChannel,
    member: discord.Member | None = None,
):
    await interaction.response.defer(ephemeral=True)
    guild_id = str(interaction.guild_id)
    author_id = member.id if member else DEFAULT_AUTHOR_ID
    cfg = {
        "vouch_channel": vouch_channel.id,
        "voice_channel": voice_channel.id,
        "author_id": author_id,
    }
    bot.config[guild_id] = cfg
    save_config(bot.config)

    count = await count_forwards(vouch_channel, author_id)
    bot.counts[guild_id] = count

    try:
        await voice_channel.edit(name=f"Vouches: {count}")
        rename_note = "The voice channel was renamed now."
    except discord.HTTPException as exc:
        rename_note = f"Could not rename the voice channel: {exc}"

    await interaction.followup.send(
        f"Setup saved. Counted {count} forwarded vouches in {vouch_channel.mention}. {rename_note}",
        ephemeral=True,
    )


@setup.error
async def setup_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        msg = "You need the Manage Server permission to use this command."
    else:
        msg = f"Error: {error}"
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


bot.run(TOKEN)
