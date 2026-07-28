import hmac
import os
import re
import threading
import uuid

from flask import Flask, jsonify, request, send_file
from waitress import serve

from utils import kick, webhook_bus
from utils.config import APP_BASE_URL, DATA_DIR, FLASK_PORT, KICK_WEBHOOK_PATH
from utils.helpers import log
from utils.proof_page import build_proof_page
from utils.secrets import UPLOAD_SECRET

BASE_DIR        = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR      = os.path.join(BASE_DIR, "static_pages")
TRANSCRIPTS_DIR = os.path.join(DATA_DIR, "transcripts")
ICONS_DIR       = os.path.join(DATA_DIR, "icons")
MEDIA_DIR       = os.path.join(DATA_DIR, "media")
GIVEAWAY_DB     = os.path.join(DATA_DIR, "giveaways.db")

MAX_UPLOAD_BYTES = 256 * 1024 * 1024
HTML_HEADERS     = {"Content-Type": "text/html; charset=utf-8"}
SAFE_NAME        = re.compile(r"^[A-Za-z0-9._-]+$")
WSGI_THREADS     = 8

MEDIA_CACHE_SECONDS = 60 * 60 * 24 * 365

flask_app = Flask(__name__)
flask_app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES


def safe_join(directory: str, filename: str) -> str | None:
    if not filename or filename in (".", "..") or not SAFE_NAME.match(filename):
        return None
    resolved = os.path.realpath(os.path.join(directory, filename))
    if os.path.commonpath((os.path.realpath(directory), resolved)) != os.path.realpath(directory):
        return None
    return resolved


def static_page(filename: str):
    return send_file(os.path.join(STATIC_DIR, filename))


def transcript_path(transcript_id: str) -> str | None:
    return safe_join(TRANSCRIPTS_DIR, f"{transcript_id}.html")


@flask_app.route("/")
def index():
    return static_page("waltandyworld.html")


@flask_app.route("/logo.png")
def waltandyworld_logo():
    return static_page("logo.png")


@flask_app.route("/icons/<filename>")
def serve_icon(filename):
    path = safe_join(ICONS_DIR, filename)
    if not path or not os.path.isfile(path):
        return "Not found", 404
    return send_file(path)


@flask_app.route("/media/<filename>")
def serve_media(filename):
    path = safe_join(MEDIA_DIR, filename)
    if not path or not os.path.isfile(path):
        return "Not found", 404
    return send_file(path, max_age=MEDIA_CACHE_SECONDS)


@flask_app.route("/giveaway/<int:message_id>")
def verify_giveaway(message_id):
    body, status = build_proof_page(GIVEAWAY_DB, message_id)
    return body, status, HTML_HEADERS


@flask_app.route(KICK_WEBHOOK_PATH, methods=["POST"])
def kick_webhook():
    body       = request.get_data()
    message_id = request.headers.get(kick.HEADER_MESSAGE_ID, "")
    timestamp  = request.headers.get(kick.HEADER_TIMESTAMP, "")
    signature  = request.headers.get(kick.HEADER_SIGNATURE, "")
    event_type = request.headers.get(kick.HEADER_EVENT_TYPE, "")

    if not kick.verify_signature(message_id, timestamp, body, signature):
        log.warning(f"[Kick] ✗ rejected {event_type or 'event'} — bad signature")
        return jsonify({"error": "Invalid signature"}), 400

    if not kick.timestamp_fresh(timestamp):
        log.warning(f"[Kick] ✗ rejected {event_type or 'event'} — stale timestamp")
        return jsonify({"error": "Stale timestamp"}), 400

    if webhook_bus.already_seen(message_id):
        return jsonify({"status": "duplicate"}), 200

    payload = request.get_json(silent=True) or {}
    if not webhook_bus.dispatch(event_type, payload):
        return jsonify({"error": "Bot not ready"}), 503
    return jsonify({"status": "ok"}), 200


@flask_app.route("/transcript/upload", methods=["POST"])
def upload_transcript():
    if not hmac.compare_digest(request.headers.get("X-Upload-Token", ""), UPLOAD_SECRET):
        log.warning("[Transcript] ✗ upload rejected — bad token")
        return jsonify({"error": "Unauthorized"}), 401

    html = request.get_data().decode("utf-8", errors="replace")
    if not html:
        log.warning("[Transcript] ✗ upload rejected — empty body")
        return jsonify({"error": "No HTML"}), 400

    transcript_id = str(uuid.uuid4())
    path          = transcript_path(transcript_id)
    if not path:
        return jsonify({"error": "Could not allocate transcript"}), 500
    try:
        os.makedirs(TRANSCRIPTS_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(html)
    except OSError as error:
        log.error(f"[Transcript] ✗ write failed: {error}")
        return jsonify({"error": "Could not store transcript"}), 500

    log.info(f"[Transcript] ✔ saved {transcript_id}  ({len(html)} chars)")
    return jsonify({"url": f"{APP_BASE_URL}/transcript/{transcript_id}"})


@flask_app.route("/transcript/<transcript_id>")
def view_transcript(transcript_id):
    path = transcript_path(transcript_id)
    if not path or not os.path.isfile(path):
        return "Not found", 404
    return send_file(path, mimetype="text/html")


def ensure_directories() -> None:
    for directory in (TRANSCRIPTS_DIR, MEDIA_DIR):
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError as error:
            log.error(f"[web] ✗ could not create {directory}: {error}")


def _serve() -> None:
    try:
        serve(flask_app, host="0.0.0.0", port=FLASK_PORT, threads=WSGI_THREADS)
    except Exception as error:
        log.error(f"[Bot] ✗ web server stopped: {error}")


def start_web() -> None:
    ensure_directories()
    threading.Thread(target=_serve, daemon=True).start()
    log.info(f"[Bot] ✔ web server listening on port {FLASK_PORT}")
