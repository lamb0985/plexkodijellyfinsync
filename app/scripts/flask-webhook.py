import eventlet
eventlet.monkey_patch()
import os
import subprocess
import threading
import json
import secrets
import tempfile
import stat
import hashlib
import fcntl
from io import StringIO
from flask import Flask, request, jsonify, Response, session, render_template_string, make_response
from flask_socketio import SocketIO
from dotenv import load_dotenv, dotenv_values
from dotenv.parser import parse_stream
from pathlib import Path
from collections import OrderedDict
from functools import wraps
from rich.console import Console

app = Flask(__name__)
app.config['SECRET_KEY'] = os.getenv("SECRET_KEY") or secrets.token_hex(32)
socketio = SocketIO(app, async_mode="eventlet")

LOG_DIR = Path("/logs")
LOG_DIR.mkdir(exist_ok=True)
LOG_FILE = LOG_DIR / "flask.log"

# Always-open, line-buffered log writer
log_file_handle = open(LOG_FILE, "a", buffering=1)
console = Console(file=log_file_handle, force_terminal=True, color_system="truecolor", no_color=False)

load_dotenv("/config/.env")
SYNC_SCRIPT_FILE = os.getenv("SYNC_SCRIPT_FILE", "/scripts/plexkodijellyfinsync.py")
SYNC_STATE_FILE = os.getenv("SYNC_STATE_FILE", "/config/.last_sync_state.json")
FLASK_USERNAME = os.getenv("FLASK_USERNAME", "admin")
FLASK_PASSWORD = os.getenv("FLASK_PASSWORD", "changeme")
FLASK_WEBUI_AUTH = os.getenv("FLASK_WEBUI_AUTH", "false").lower() in ("true", "1", "yes", "on")
ENV_PATH = Path("/config/.env")
ENV_CSRF_TOKEN = secrets.token_urlsafe(32)
browser_log_columns = None
SYNC_REQUEST_FILE = Path('/config/.sync_requested')
sync_queue_lock = threading.Lock()
sync_worker = None

@socketio.on("connect")
def authorize_socket(auth=None):
    if FLASK_WEBUI_AUTH and not session.get("webui_authenticated"):
        return False

def valid_log_columns(value):
    try:
        columns = int(value)
    except (TypeError, ValueError):
        return None
    return columns if 60 <= columns <= 240 else None

@socketio.on("log_width")
def set_log_width(value):
    global browser_log_columns
    columns = valid_log_columns(value)
    if columns is not None:
        browser_log_columns = columns

def check_auth(user, pw):
    return (bool(FLASK_USERNAME and FLASK_PASSWORD)
            and (FLASK_USERNAME, FLASK_PASSWORD) != ("admin", "changeme")
            and secrets.compare_digest((user or "").encode("utf-8"), FLASK_USERNAME.encode("utf-8"))
            and secrets.compare_digest((pw or "").encode("utf-8"), FLASK_PASSWORD.encode("utf-8")))

def authenticate():
    return Response("Auth required", 401, {"WWW-Authenticate": 'Basic realm="Login Required"'})

def requires_auth(f):
    @wraps(f)
    def wrapper(*a, **k):
        auth = request.authorization
        if not (FLASK_WEBUI_AUTH and session.get("webui_authenticated")) and not (
            auth and check_auth(auth.username, auth.password)
        ):
            return authenticate()
        return f(*a, **k)
    return wrapper

@app.before_request
def protect_optional_webui():
    # Plex webhooks retain their existing unauthenticated POST contract.
    if not FLASK_WEBUI_AUTH or request.path in ("/plex", "/healthz"):
        return None
    if session.get("webui_authenticated"):
        return None
    auth = request.authorization
    if auth and check_auth(auth.username, auth.password):
        session["webui_authenticated"] = True
        return None
    return authenticate()

def env_page(message="", error="", status=200, proposed_contents=None):
    template = (Path(__file__).resolve().parent / "env.html").read_text(encoding="utf-8")
    current_contents = ENV_PATH.read_text(encoding="utf-8") if ENV_PATH.exists() else ""
    contents = current_contents if proposed_contents is None else proposed_contents
    file_version = hashlib.sha256(current_contents.encode("utf-8")).hexdigest()
    response = make_response(render_template_string(
        template, contents=contents, csrf_token=ENV_CSRF_TOKEN, file_version=file_version,
        message=message, error=error,
    ), status)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response

@app.route("/env", methods=["GET", "POST"])
@requires_auth
def edit_env():
    if request.method == "GET":
        return env_page()
    contents = request.form.get("contents")
    submitted_token = request.form.get("csrf_token", "")
    if not secrets.compare_digest(submitted_token, ENV_CSRF_TOKEN):
        return env_page(error="Invalid form token. Reload and try again.", status=403)
    if contents is None or len(contents.encode("utf-8")) > 65536:
        return env_page(error="The configuration is missing or too large.", status=400)
    current_contents = ENV_PATH.read_text(encoding="utf-8") if ENV_PATH.exists() else ""
    file_version = hashlib.sha256(current_contents.encode("utf-8")).hexdigest()
    if not secrets.compare_digest(request.form.get("file_version", ""), file_version):
        return env_page(error="The file changed since you opened this page. Reload before saving.", status=409)
    if any(binding.error for binding in parse_stream(StringIO(contents))):
        return env_page(error="The configuration contains an invalid .env line.", status=400,
                        proposed_contents=contents)
    values = dotenv_values(stream=StringIO(contents))
    if not values.get("FLASK_USERNAME") or not values.get("FLASK_PASSWORD"):
        return env_page(error="Keep FLASK_USERNAME and FLASK_PASSWORD set to use this editor.", status=400,
                        proposed_contents=contents)
    temporary_path = None
    try:
        existing_mode = stat.S_IMODE(ENV_PATH.stat().st_mode)
        fd, temporary_path = tempfile.mkstemp(prefix=".env-", dir=ENV_PATH.parent)
        os.fchmod(fd, existing_mode)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as output:
            output.write(contents)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_path, ENV_PATH)
    except OSError:
        return env_page(error="Could not save /config/.env. Check its permissions.", status=500)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)
    return env_page(message="Saved /config/.env. Restart the container to apply the new settings.")

def run_command_logged(cmd, columns=None):
    env = os.environ.copy()
    env["PKJSYNC_WEB_LOG"] = "1"
    env.pop("NO_COLOR", None)
    width = columns if columns is not None else max(160, browser_log_columns or 0)
    if width is not None:
        env["COLUMNS"] = str(width)
    with open(LOG_FILE, "a") as f:
        process = subprocess.Popen(["bash", "-c", cmd], stdout=f, stderr=subprocess.STDOUT, env=env)
        return_code = process.wait()
    if return_code:
        console.print(f"[red]❌ Command failed (exit {return_code}): {cmd}[/red]")
    else:
        console.print(f"▶ Finished command: {cmd}")
    return return_code

def drain_sync_queue():
    global sync_worker
    while True:
        with sync_queue_lock:
            if not SYNC_REQUEST_FILE.exists():
                sync_worker = None
                return
            # Leave the marker in place until the run finishes, so a web
            # process restart can recover an interrupted request.
            request_text = SYNC_REQUEST_FILE.read_text(encoding="utf-8")
            request_data = json.loads(request_text)
        try:
            if run_command_logged(f"python {SYNC_SCRIPT_FILE} --fetched --wait-lock",
                                  request_data.get("columns")) == 0:
                console.print("▶ Queued sync completed")
        except Exception as e:
            console.print(f"[red]Error running queued sync:[/red] {e}")
        with sync_queue_lock:
            if (SYNC_REQUEST_FILE.exists() and
                    SYNC_REQUEST_FILE.read_text(encoding="utf-8") == request_text):
                SYNC_REQUEST_FILE.unlink()

def queue_sync(columns=None):
    global sync_worker
    with sync_queue_lock:
        # A single durable pending marker coalesces bursts of webhook events.
        temporary = SYNC_REQUEST_FILE.with_suffix('.requested-tmp')
        temporary.write_text(json.dumps({"columns": columns, "id": secrets.token_hex(16)}), encoding="utf-8")
        os.replace(temporary, SYNC_REQUEST_FILE)
        if sync_worker is None or not sync_worker.is_alive():
            sync_worker = threading.Thread(target=drain_sync_queue, daemon=True)
            sync_worker.start()

@app.route("/healthz", methods=["GET"])
def healthz():
    return jsonify({"status": "ok"}), 200

@app.route("/plex", methods=["POST"])
def plex():
    data = (request.get_json(force=True) if request.content_type.startswith("application/json") else json.loads(request.form.get("payload", "{}")) if request.content_type.startswith("multipart/form-data") else {})
    event = data.get("event")
    if event in ("media.pause", "media.stop", "media.scrobble", "media.view"):
        queue_sync()
        console.print(f"[green]Plex event '{event}' → sync queued[/green]")
    else:
        console.print(f"[yellow]Plex event '{event}' ignored[/yellow]")
    return jsonify({"status": "received", "event": event}), 200

@app.route("/logs", methods=["GET"])
#@requires_auth
def logs_homepage():
    try:
        # Locates dashboard.html relative to app.py container or local directory
        base_dir = Path(__file__).resolve().parent
        paths_to_check = [base_dir / "dashboard.html", base_dir / "templates" / "dashboard.html"]
        for p in paths_to_check:
            if p.exists():
                return p.read_text(encoding="utf-8")
        return f"Error: 'dashboard.html' not found.", 404
    except Exception as e:
        return f"Error loading dashboard: {str(e)}", 500

@app.route("/ui-theme.css", methods=["GET"])
def ui_theme():
    css = (Path(__file__).resolve().parent / "webui-theme.css").read_text(encoding="utf-8")
    response = Response(css, mimetype="text/css")
    response.headers["Cache-Control"] = "no-cache"
    return response

@app.route("/brand-banner.png", methods=["GET"])
def brand_banner():
    image = (Path(__file__).resolve().parent / "brand-banner.png").read_bytes()
    return Response(image, mimetype="image/png")

@app.route("/platform-icon/<name>", methods=["GET"])
def platform_icon(name):
    icons = {"plex": ("plex.png", "image/png"),
             "kodi": ("kodi.svg", "image/svg+xml"),
             "jellyfin": ("jellyfin.svg", "image/svg+xml")}
    if name not in icons:
        return "Unknown platform", 404
    filename, mimetype = icons[name]
    icon = Path(__file__).resolve().parent / "platform-icons" / filename
    return Response(icon.read_bytes(), mimetype=mimetype)

@app.route("/ui-modal.js", methods=["GET"])
def ui_modal():
    script = (Path(__file__).resolve().parent / "webui-modal.js").read_text(encoding="utf-8")
    response = Response(script, mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-cache"
    return response

@app.route("/webui-summary.js", methods=["GET"])
def ui_summary():
    script = (Path(__file__).resolve().parent / "webui-summary.js").read_text(encoding="utf-8")
    response = Response(script, mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-cache"
    return response

@app.route("/status-page", methods=["GET"])
def status_page():
    try:
        page = Path(__file__).resolve().parent / "status.html"
        return page.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "Error: 'status.html' not found.", 404

@app.route("/", methods=["GET"])
@app.route("/dashboard", methods=["GET"])
#@requires_auth
def homepage():
    try:
        # Locates alt.html directly where app.py lives
        base_dir = Path(__file__).resolve().parent
        paths_to_check = [base_dir / "tracker.html", Path("/scripts/tracker.html"), base_dir / "templates" / "alt.html"]
        
        for p in paths_to_check:
            if p.exists():
                return p.read_text(encoding="utf-8")
                
        return "Error: 'tracker.html' not found on application path.", 404
    except Exception as e:
        return f"Error loading tracker dashboard: {str(e)}", 500

@app.route("/sync", methods=["GET", "POST"])
#@requires_auth
def sync():
    queue_sync(valid_log_columns(request.args.get("columns")))
    return jsonify({"status": "Manual sync queued"}), 200

@app.route("/reset", methods=["GET", "POST"])
#@requires_auth
def reset_sync():
    try:
        with open("/tmp/plexkodijellyfinsync.lock", "a+") as sync_lock:
            try:
                fcntl.flock(sync_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return jsonify({"error": "Sync is running; try Reset again when it finishes"}), 409
            with open(SYNC_STATE_FILE, "w") as f:
                json.dump({}, f, indent=2)
        console.print("Sync states reset")
        queue_sync(valid_log_columns(request.args.get("columns")))
        return jsonify({"status": "Sync state reset, sync queued"}), 200
    except Exception as e:
        console.print(f"[red]Reset failed:[/red] {e}")
        return jsonify({"error": str(e)}), 500

@app.route("/api/logs", methods=["GET"])
def recent_logs():
    # Return a bounded tail so opening the dashboard immediately shows recent output.
    try:
        with open(LOG_FILE, "rb") as log:
            log.seek(0, os.SEEK_END)
            start = max(0, log.tell() - 262144)
            log.seek(start)
            if start:
                log.readline()  # discard the partial first line
            data = log.read().decode("utf-8", errors="replace")
    except OSError:
        data = ""
    response = Response(data, mimetype="text/plain; charset=utf-8")
    response.headers["Cache-Control"] = "no-store"
    return response

@app.route("/status", methods=["GET"])
#@requires_auth
def status():
    if os.path.exists(SYNC_STATE_FILE):
        try:
            raw = json.load(open(SYNC_STATE_FILE))
            ordered = OrderedDict()
            for k in sorted(raw):
                ordered[k] = OrderedDict((p, raw[k][p]) for p in ("plex","kodi","jellyfin") if p in raw[k])
            return jsonify({"status": "✅ Sync status loaded", "data": ordered}), 200
        except Exception as e:
            console.print(f"[red]Status read failed:[/red] {e}")
            return jsonify({"status":"❌ Failed to read", "error": str(e)}), 500
    return jsonify({"status":"📭 No sync status", "path": str(SYNC_STATE_FILE)}), 404

def tail_log():
    with open(LOG_FILE) as f:
        f.seek(0, os.SEEK_END)
        while True:
            line = f.readline()
            if line:
                socketio.emit("log_update", line.rstrip())
            else:
                eventlet.sleep(0.2)

if __name__ == "__main__":
    threading.Thread(target=tail_log, daemon=True).start()
    if SYNC_REQUEST_FILE.exists():
        with sync_queue_lock:
            sync_worker = threading.Thread(target=drain_sync_queue, daemon=True)
            sync_worker.start()
    console.print("▶ Flask & SocketIO listening on http://0.0.0.0:5000")
    socketio.run(app, host="0.0.0.0", port=5000)
