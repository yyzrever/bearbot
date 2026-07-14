import os
import uuid
import threading
import logging

import discord
from discord.ext import commands
from flask import Flask, request, jsonify, send_file

from utils.config import DATA_DIR, APP_BASE_URL, FLASK_PORT, GUILD_ID
from utils.secrets import DISCORD_TOKEN, UPLOAD_SECRET

TRANSCRIPTS_DIR = os.path.join(DATA_DIR, "transcripts")
os.makedirs(TRANSCRIPTS_DIR, exist_ok=True)

logging.getLogger("werkzeug").setLevel(logging.ERROR)

flask_app = Flask(__name__)
flask_app.config["MAX_CONTENT_LENGTH"] = 256 * 1024 * 1024


def start_flask() -> None:
    threading.Thread(
        target=lambda: flask_app.run(host="0.0.0.0", port=FLASK_PORT, use_reloader=False),
        daemon=True,
    ).start()
    print(f"[Bot] ✔ Flask listening on port {FLASK_PORT}")


@flask_app.route("/")
def index():
    return "OK", 200


@flask_app.route("/transcript/upload", methods=["POST"])
def upload_transcript():
    if request.headers.get("X-Upload-Token") != UPLOAD_SECRET:
        print("[Transcript] ✗ upload rejected — bad token")
        return jsonify({"error": "Unauthorized"}), 401

    html = request.data.decode("utf-8")
    if not html:
        print("[Transcript] ✗ upload rejected — empty body")
        return jsonify({"error": "No HTML"}), 400

    transcript_id = str(uuid.uuid4())
    path          = os.path.join(TRANSCRIPTS_DIR, f"{transcript_id}.html")

    with open(path, "w", encoding="utf-8") as f:
        f.write(html)

    url = f"{APP_BASE_URL}/transcript/{transcript_id}"
    print(f"[Transcript] ✔ saved {transcript_id}  ({len(html)} chars)")
    return jsonify({"url": url})


@flask_app.route("/icons/<filename>")
def serve_icon(filename):
    path = os.path.join(DATA_DIR, "icons", filename)
    if not os.path.exists(path):
        return "Not found", 404
    return send_file(path)


@flask_app.route("/transcript/<transcript_id>")
def view_transcript(transcript_id):
    path = os.path.join(TRANSCRIPTS_DIR, f"{transcript_id}.html")
    if not os.path.exists(path):
        return "Not found", 404
    return send_file(path, mimetype="text/html")


class BadLuckBearBot(commands.Bot):
    def __init__(self):
        intents                 = discord.Intents.default()
        intents.members         = True
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        extensions = [
            "cogs.welcomer",
            "cogs.kicklive",
            "cogs.giveaway",
            "cogs.tickets",
            "cogs.purge",
            "cogs.crypto_sender",
            "cogs.logging",
        ]
        for ext in extensions:
            try:
                await self.load_extension(ext)
                print(f"[Bot] ✔ loaded {ext}")
            except Exception as e:
                print(f"[Bot] ✗ failed to load {ext}: {e}")

        try:
            await self.tree.sync(guild=discord.Object(id=GUILD_ID))
            print("[Bot] ✔ slash commands synced")
        except Exception as e:
            print(f"[Bot] ✗ slash command sync failed: {e}")

    async def on_ready(self):
        print(f"[Bot] ✔ ready as {self.user}  (id={self.user.id})")  # type: ignore[union-attr]


bot = BadLuckBearBot()
start_flask()
bot.run(DISCORD_TOKEN)
