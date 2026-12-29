#!/usr/bin/env python3
"""TuneX — personal music player. Python stdlib + SQLite only.

Legal sources only:
  Spotify  (Web API metadata/search; Embed playback, or Web Playback SDK
            with the listener's own Premium authorization; never downloadable)
  Jamendo  (full tracks; download ONLY when audiodownload_allowed)
  Audius   (full tracks; download ONLY when is_downloadable)
  iTunes   (30-second previews + podcast directory; never downloadable here)
  LRCLIB   (lyrics)   Radio Browser (public radio streams)
Downloads are re-verified server-side against the source API before any
byte is fetched, so a forged client request cannot download restricted audio.
"""
import base64, hashlib, html, ipaddress, json, mimetypes, os, re, secrets, socket, sqlite3, ssl
import sys, threading, time, urllib.error, urllib.parse, urllib.request
import uuid, webbrowser, xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("TUNEX_DATA", BASE / "data"))
DL_DIR, LOCAL_DIR = DATA / "downloads", DATA / "local"
DB_PATH = DATA / "tunex.db"
UA = "TuneX/1.2.2 (personal, non-commercial music player)"
APP_NAME = "TuneX"

# ---------------------------------------------------------------- categories
# Six language families. Each chip is a real search term sent to the sources.
CATEGORIES = [
    {"id": "punjabi", "label": "Punjabi / Saraiki", "native": "ਪੰਜਾਬੀ · سرائیکی",
     "terms": ["punjabi song", "saraiki song", "punjabi sufi", "punjabi folk",
               "bhangra", "saraiki folk", "punjabi ghazal"]},
    {"id": "urdu", "label": "Urdu / Hindi", "native": "اردو · हिन्दी",
     "terms": ["urdu ghazal", "coke studio", "urdu song", "hindi song",
               "bollywood", "naat", "qawwali", "urdu sufi"]},
    {"id": "pashto", "label": "Pashto", "native": "پښتو",
     "terms": ["pashto song", "pashto attan", "pashto ghazal", "pashto folk",
               "afghan song"]},
    {"id": "turkish", "label": "Turkish", "native": "Türkçe",
     "terms": ["turkish pop", "turkish folk", "turkish song", "anatolian rock",
               "turkish sufi"]},
    {"id": "arabic", "label": "Arabic", "native": "العربية",
     "terms": ["arabic nasheed", "arabic pop", "arabic oud", "arabic song",
               "levantine folk"]},
    {"id": "english", "label": "English", "native": "English",
     "terms": ["english pop", "lofi beats", "english rock", "acoustic cover",
               "electronic dance"]},
]
RADIO_LANGS = ["urdu", "punjabi", "pashto", "sindhi", "english", "arabic", "turkish", "hindi"]

# ------------------------------------------------------------------- config
def load_dotenv():
    env = {}
    p = BASE / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env

DOTENV = load_dotenv()

SPOTIFY_TIER = "Personal"  # assumed if unknown; confirm in Dashboard (Client ID alone does not identify tier)
SPOTIFY_SCOPES = "streaming user-read-email user-read-private user-modify-playback-state"
SPOTIFY_API_BASE = "https://api.spotify.com/v1"
# Only endpoints present in the Personal OpenAPI spec that TuneX uses.
SPOTIFY_ALLOWED_ENDPOINTS = {("GET", "/search"), ("GET", "/me"), ("PUT", "/me/player/play")}
_PLACEHOLDERS = {"", "paste_your_client_id_here", "paste_your_spotify_client_id_here",
                 "paste_your_spotify_client_secret_here", "changeme", "placeholder"}
def _real(v):
    v = (v or "").strip()
    return "" if v.lower() in _PLACEHOLDERS else v

def jamendo_client_id():
    return (get_setting("jamendo_client_id") or os.environ.get("JAMENDO_CLIENT_ID")
            or DOTENV.get("JAMENDO_CLIENT_ID") or "").strip()

def spotify_client_id():
    return (get_setting("spotify_client_id") or os.environ.get("SPOTIFY_CLIENT_ID")
            or DOTENV.get("SPOTIFY_CLIENT_ID") or "").strip()

def spotify_client_secret():
    # Secret lives only in environment/.env on this computer — never in the
    # browser, Settings form, database, export or client-side code.
    return _real(os.environ.get("SPOTIFY_CLIENT_SECRET") or DOTENV.get("SPOTIFY_CLIENT_SECRET"))

def spotify_redirect_uri():
    return (os.environ.get("SPOTIFY_REDIRECT_URI") or DOTENV.get("SPOTIFY_REDIRECT_URI")
            or f"http://127.0.0.1:{os.environ.get('PORT', '8765')}/api/spotify/callback").strip()

def spotify_redirect_valid(uri=None):
    uri = uri or spotify_redirect_uri()
    try:
        u = urllib.parse.urlparse(uri)
    except Exception:
        return False
    if "*" in uri or not u.hostname or u.hostname == "localhost":
        return False
    if u.scheme == "https":
        return True
    # HTTP only for loopback IP literals, with an explicit port.
    return u.scheme == "http" and u.hostname in ("127.0.0.1", "::1") and bool(u.port)

def spotify_configured():
    return bool(spotify_client_id() and spotify_client_secret())

def spotify_authorized():
    return bool(get_setting("spotify_refresh_token") or get_setting("spotify_access_token"))

def spotify_status():
    return {"configured": spotify_configured(), "authorized": spotify_authorized(),
            "premium": get_setting("spotify_product", "") == "premium",
            "product": get_setting("spotify_product", "") or "",
            "display_name": get_setting("spotify_display_name", "") or "",
            "redirect_uri": spotify_redirect_uri(), "redirect_valid": spotify_redirect_valid(),
            "tier": SPOTIFY_TIER, "personal_noncommercial": True,
            "owner_premium_required": True, "allowlist_max_users": 5,
            "secret_configured": bool(spotify_client_secret()),
            "scopes": SPOTIFY_SCOPES.split(),
            "tls_ca_bundle": bool(ca_bundle_path()), "tls_verified": True,
            "client_id_hint": ("••••" + spotify_client_id()[-2:]) if len(spotify_client_id()) > 2 else ""}

# ---------------------------------------------------------------------- db
_lock = threading.Lock()
def db():
    DATA.mkdir(parents=True, exist_ok=True)
    DL_DIR.mkdir(parents=True, exist_ok=True)
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS tracks(track_key TEXT PRIMARY KEY, data TEXT NOT NULL, updated REAL);
CREATE TABLE IF NOT EXISTS playlists(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
  name_norm TEXT NOT NULL UNIQUE, created REAL);
CREATE TABLE IF NOT EXISTS playlist_tracks(playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
  track_key TEXT NOT NULL, position INTEGER NOT NULL, PRIMARY KEY(playlist_id, track_key));
CREATE TABLE IF NOT EXISTS liked(track_key TEXT PRIMARY KEY, added REAL);
CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY AUTOINCREMENT, track_key TEXT,
  seconds REAL DEFAULT 0, played_at REAL);
CREATE TABLE IF NOT EXISTS downloads(id INTEGER PRIMARY KEY AUTOINCREMENT, track_key TEXT UNIQUE,
  filename TEXT, licence TEXT, size INTEGER, sha256 TEXT, downloaded_at REAL);
CREATE TABLE IF NOT EXISTS local_files(id INTEGER PRIMARY KEY AUTOINCREMENT, track_key TEXT UNIQUE,
  filename TEXT, title TEXT, size INTEGER, added REAL);
CREATE TABLE IF NOT EXISTS radio_favs(stationuuid TEXT PRIMARY KEY, data TEXT, added REAL);
CREATE TABLE IF NOT EXISTS api_cache(key TEXT PRIMARY KEY, data TEXT, ts REAL);
"""
def init_db():
    with _lock, db() as con:
        con.executescript(SCHEMA)
        # Migration to Personal-tier rules: purge any legacy DB-stored secret
        # and persisted unified-search cache (it may contain Spotify content;
        # Spotify responses are now memory-only, short-lived, quota-saving).
        con.execute("DELETE FROM settings WHERE key='spotify_client_secret'")
        con.execute("DELETE FROM api_cache WHERE key LIKE 'search:%'")
    for path, mode in ((DATA, 0o700), (DB_PATH, 0o600)):
        try:
            os.chmod(path, mode)
        except OSError:
            pass  # Windows ACLs differ; tokens still never leave this machine/export

def get_setting(key, default=None):
    try:
        with db() as con:
            r = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default
    except sqlite3.Error:
        return default

def set_setting(key, value):
    with _lock, db() as con:
        con.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

def cache_get(key, ttl):
    with db() as con:
        r = con.execute("SELECT data,ts FROM api_cache WHERE key=?", (key,)).fetchone()
    if r and time.time() - r["ts"] < ttl:
        return json.loads(r["data"])
    return None

def cache_put(key, data):
    with _lock, db() as con:
        con.execute("INSERT INTO api_cache(key,data,ts) VALUES(?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET data=excluded.data, ts=excluded.ts",
                    (key, json.dumps(data), time.time()))

def upsert_track(track):
    with _lock, db() as con:
        con.execute("INSERT INTO tracks(track_key,data,updated) VALUES(?,?,?) "
                    "ON CONFLICT(track_key) DO UPDATE SET data=excluded.data, updated=excluded.updated",
                    (track["id"], json.dumps(track), time.time()))

def get_track(track_key):
    with db() as con:
        r = con.execute("SELECT data FROM tracks WHERE track_key=?", (track_key,)).fetchone()
    return json.loads(r["data"]) if r else None

def liked_keys():
    with db() as con:
        return {r["track_key"] for r in con.execute("SELECT track_key FROM liked")}

def downloaded_keys():
    with db() as con:
        return {r["track_key"] for r in con.execute("SELECT track_key FROM downloads")}

def decorate(tracks):
    liked, dl = liked_keys(), downloaded_keys()
    for t in tracks:
        t["liked"] = t["id"] in liked
        t["downloaded"] = t["id"] in dl
    return tracks

# --------------------------------------------------------------- http fetch
class SourceError(Exception):
    def __init__(self, message, status=None, reason="", retry_after=None):
        super().__init__(message)
        self.status, self.reason, self.retry_after = status, reason or "", retry_after

# --------------------------------------------------------------- TLS / CA
# Windows Python installs sometimes ship without a usable CA store, which
# made Spotify fail with CERTIFICATE_VERIFY_FAILED ("unable to get local
# issuer certificate") even though the keys were correct. TuneX therefore
# bundles Mozilla's root certificates via certifi (vendor/certifi/cacert.pem,
# MPL-2.0, see vendor/certifi/LICENSE). Strategy: try the operating system's
# default verified context first; ONLY on a certificate-verification failure,
# retry once with a verified context built from the bundled certifi roots.
# Verification is never disabled: no unverified context anywhere.
BUNDLED_CA = BASE / "vendor" / "certifi" / "cacert.pem"

def ca_bundle_path():
    """Bundled certifi roots first, then an installed certifi if present."""
    if BUNDLED_CA.exists():
        return str(BUNDLED_CA)
    try:
        import certifi  # optional; bundled copy normally wins
        where = certifi.where()
        if where and Path(where).exists():
            return where
    except Exception:
        pass
    return ""

def verified_ssl_context():
    """A fully verified TLS context using the bundled certifi CA roots."""
    bundle = ca_bundle_path()
    if not bundle:
        return ssl.create_default_context()
    ctx = ssl.create_default_context(cafile=bundle)
    # create_default_context already sets these; assert the invariant so a
    # future edit cannot silently weaken verification.
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    return ctx

def _is_cert_verify_error(e):
    reason = getattr(e, "reason", e)
    return (isinstance(reason, ssl.SSLCertVerificationError)
            or "CERTIFICATE_VERIFY_FAILED" in str(e)
            or "unable to get local issuer certificate" in str(e))

def urlopen_verified(req, timeout=12):
    """urlopen with system roots, falling back once to bundled certifi roots
    on certificate-verification failure. Always verified, never unverified."""
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except (urllib.error.URLError, ssl.SSLError) as e:
        if not _is_cert_verify_error(e) or not ca_bundle_path():
            raise
        return urllib.request.urlopen(req, timeout=timeout,
                                      context=verified_ssl_context())


def _http_error(e, service=""):
    detail, reason = "", ""
    try:
        d = json.loads(e.read(20000).decode("utf-8", "replace"))
        err = d.get("error")
        if isinstance(err, dict):
            detail, reason = err.get("message") or "", err.get("reason") or d.get("reason") or ""
        else:
            detail, reason = d.get("error_description") or err or "", d.get("reason") or ""
    except Exception:
        pass
    retry = e.headers.get("Retry-After") if getattr(e, "headers", None) else None
    try:
        retry = int(retry) if retry is not None else None
    except (TypeError, ValueError):
        retry = None
    msg = f"{service + ' ' if service else ''}HTTP {e.code}" + (f": {detail}" if detail else "")
    return SourceError(msg, status=e.code, reason=str(reason), retry_after=retry)

def fetch_json(url, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urlopen_verified(req, timeout=timeout) as r:
            return json.loads(r.read(8_000_000).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise _http_error(e) from e
    except Exception as e:
        raise SourceError(("TLS certificate verification failed even with bundled CA roots — check PC date/time and antivirus HTTPS scanning" if _is_cert_verify_error(e) else str(e)[:160])) from e

def q(s):
    return urllib.parse.quote(str(s), safe="")

def fetch_json_headers(url, headers=None, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
    try:
        with urlopen_verified(req, timeout=timeout) as r:
            raw = r.read(8_000_000)
            return json.loads(raw.decode("utf-8", "replace")) if raw else {}
    except urllib.error.HTTPError as e:
        raise _http_error(e) from e
    except Exception as e:
        raise SourceError(("TLS certificate verification failed even with bundled CA roots — check PC date/time and antivirus HTTPS scanning" if _is_cert_verify_error(e) else str(e)[:160])) from e

def post_form(url, fields, headers=None, timeout=15):
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(url, data=data, method="POST",
        headers={"User-Agent": UA, "Accept": "application/json",
                 "Content-Type": "application/x-www-form-urlencoded", **(headers or {})})
    try:
        with urlopen_verified(req, timeout=timeout) as r:
            raw = r.read(2_000_000)
            return json.loads(raw.decode("utf-8", "replace")) if raw else {}
    except urllib.error.HTTPError as e:
        raise _http_error(e) from e
    except Exception as e:
        raise SourceError(("TLS certificate verification failed even with bundled CA roots — check PC date/time and antivirus HTTPS scanning" if _is_cert_verify_error(e) else str(e)[:160])) from e

def put_json(url, payload, headers=None, timeout=15):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="PUT",
        headers={"User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json", **(headers or {})})
    try:
        with urlopen_verified(req, timeout=timeout) as r:
            raw = r.read(2_000_000)
            return json.loads(raw.decode("utf-8", "replace")) if raw else {}
    except urllib.error.HTTPError as e:
        raise _http_error(e) from e
    except Exception as e:
        raise SourceError(("TLS certificate verification failed even with bundled CA roots — check PC date/time and antivirus HTTPS scanning" if _is_cert_verify_error(e) else str(e)[:160])) from e

# ------------------------------------------------------------- normalisers
def norm_jamendo(x):
    allowed = bool(x.get("audiodownload_allowed"))
    return {
        "id": f"jamendo:{x.get('id')}", "source": "jamendo", "source_id": str(x.get("id")),
        "title": x.get("name") or "Untitled", "artist": x.get("artist_name") or "Unknown artist",
        "album": x.get("album_name") or "", "duration": int(x.get("duration") or 0),
        "artwork": x.get("image") or x.get("album_image") or "",
        "stream_url": x.get("audio") or "", "preview": False,
        "downloadable": allowed,
        "download_reason": "" if allowed else "Artist did not allow download on Jamendo",
        "licence": x.get("license_ccurl") or "Creative Commons (see Jamendo page)",
        "genre": "", "page_url": x.get("shareurl") or x.get("prourl") or "",
    }

def norm_audius(x):
    art = x.get("artwork") or {}
    # is_downloadable alone is not enough: gated tracks (USDC purchase /
    # follow gate) report access.download=false — those stay stream-only.
    access = x.get("access") or {}
    gated = bool(x.get("download_conditions")) or access.get("download") is False
    allowed = bool(x.get("is_downloadable")) and not gated
    return {
        "id": f"audius:{x.get('id')}", "source": "audius", "source_id": str(x.get("id")),
        "title": x.get("title") or "Untitled",
        "artist": (x.get("user") or {}).get("name") or "Unknown artist",
        "album": "", "duration": int(x.get("duration") or 0),
        "artwork": art.get("480x480") or art.get("150x150") or art.get("1000x1000") or "",
        "stream_url": f"https://api.audius.co/v1/tracks/{q(x.get('id'))}/stream?app_name={APP_NAME}",
        "preview": False, "downloadable": allowed,
        "download_reason": "" if allowed else (
            "Download is gated on Audius (purchase/follow) — stream only here" if gated
            else "Artist did not enable download on Audius"),
        "licence": "Audius artist terms" + (f" · {x.get('license')}" if x.get("license") else ""),
        "genre": x.get("genre") or "", "page_url": "https://audius.co" + (x.get("permalink") or ""),
    }

def norm_itunes(x):
    art = (x.get("artworkUrl100") or "").replace("100x100", "600x600")
    return {
        "id": f"itunes:{x.get('trackId')}", "source": "itunes", "source_id": str(x.get("trackId")),
        "title": x.get("trackName") or "Untitled", "artist": x.get("artistName") or "Unknown artist",
        "album": x.get("collectionName") or "",
        "duration": int((x.get("trackTimeMillis") or 30000) / 1000),
        "artwork": art, "stream_url": x.get("previewUrl") or "", "preview": True,
        "downloadable": False,
        "download_reason": "30-second Apple preview — download is not licensed",
        "licence": "Apple preview only", "genre": x.get("primaryGenreName") or "",
        "page_url": x.get("trackViewUrl") or "",
    }

def norm_spotify(x):
    album = x.get("album") or {}
    images = album.get("images") or []
    artists = ", ".join(a.get("name", "") for a in x.get("artists", []) if a.get("name"))
    sid = str(x.get("id") or "")
    return {
        "id": f"spotify:{sid}", "source": "spotify", "source_id": sid,
        "title": x.get("name") or "Untitled", "artist": artists or "Unknown artist",
        "album": album.get("name") or "", "duration": int((x.get("duration_ms") or 0) / 1000),
        "artwork": images[0].get("url", "") if images else "",
        # No stream URL is ever exposed/captured. Playback stays inside
        # Spotify's Embed or the authorized Web Playback SDK.
        "stream_url": "", "preview": False, "playback_kind": "spotify",
        "embed_url": f"https://open.spotify.com/embed/track/{sid}?utm_source=generator",
        "spotify_uri": x.get("uri") or f"spotify:track:{sid}",
        "downloadable": False,
        "download_reason": "Spotify is streaming-only in TuneX — no download button",
        "licence": "Spotify catalogue · stream in Spotify player",
        "genre": "", "page_url": (x.get("external_urls") or {}).get("spotify") or f"https://open.spotify.com/track/{sid}",
        "popularity": int(x.get("popularity") or 0), "explicit": bool(x.get("explicit")),
        "isrc": (x.get("external_ids") or {}).get("isrc") or "",
    }

# ------------------------------------------------------------------ sources
def search_jamendo(term, limit):
    cid = jamendo_client_id()
    if not cid:
        raise SourceError("Jamendo client_id not set — add it in Settings (free at devportal.jamendo.com)")
    url = (f"https://api.jamendo.com/v3.0/tracks/?client_id={q(cid)}&format=json"
           f"&limit={limit}&search={q(term)}&audioformat=mp32&order=popularity_total")
    d = fetch_json(url)
    head = d.get("headers") or {}
    if head.get("status") != "success":
        raise SourceError(head.get("error_message") or "Jamendo error")
    return [norm_jamendo(x) for x in d.get("results", []) if x.get("audio")]

def search_audius(term, limit):
    d = fetch_json(f"https://api.audius.co/v1/tracks/search?query={q(term)}&app_name={APP_NAME}")
    return [norm_audius(x) for x in (d.get("data") or [])[:limit] if x.get("is_streamable", True)]

def audius_trending(limit):
    d = fetch_json(f"https://api.audius.co/v1/tracks/trending?app_name={APP_NAME}")
    return [norm_audius(x) for x in (d.get("data") or [])[:limit]]

def search_itunes(term, limit):
    d = fetch_json(f"https://itunes.apple.com/search?term={q(term)}&media=music&entity=song"
                   f"&limit={limit}&country=PK")
    return [norm_itunes(x) for x in d.get("results", []) if x.get("previewUrl")]

_spotify_quota_blocked = set()   # endpoints stopped after QUOTA_EXCEEDED (no auto-retry)
_spotify_search_cache = {}       # memory-only, 5 min: quota-saving, never persisted
def _spotify_error_message(e, context):
    if e.status == 400:
        return f"Spotify rejected the request (400) — check the app setup/redirect URI. {e}"
    if e.status == 401:
        return "Spotify authorization expired or invalid (401) — reconnect Spotify in Settings."
    if e.status == 403:
        causes = ("Likely causes: the signed-in user is not on the Personal app allowlist "
                  "(owner + up to 5 users in Dashboard → User Management), the app owner "
                  "does not have Spotify Premium (required for every Personal-tier request), "
                  "or a required scope is missing")
        if context == "playback":
            causes += ", or the signed-in user does not have Premium (required to control playback)"
        return f"Spotify refused access (403). {causes}. {e}"
    if e.status == 404:
        return f"Spotify could not find that item/device (404) — it may be unavailable in this market. {e}"
    if e.status == 429:
        if e.reason == "QUOTA_EXCEEDED":
            return ("Spotify Personal quota exceeded (429 QUOTA_EXCEEDED) — TuneX has stopped "
                    "calling this endpoint and will not retry automatically. Other sources still work.")
        wait = f" Retry after {e.retry_after} seconds." if e.retry_after else ""
        return f"Spotify rate limit reached (429).{wait} Other sources still work."
    if e.status and e.status >= 500:
        return f"Spotify service error ({e.status}) — try again later; other sources still work."
    return str(e)

def spotify_api(method, path, token, params=None, payload=None, context="search"):
    """Single gate for Web API calls: Personal-spec endpoints only, 429/403 rules."""
    if (method, path) not in SPOTIFY_ALLOWED_ENDPOINTS:
        raise SourceError(f"Spotify endpoint {method} {path} is not in TuneX's Personal-spec allowlist")
    if path in _spotify_quota_blocked:
        raise SourceError(_spotify_error_message(SourceError("", 429, "QUOTA_EXCEEDED"), context),
                          status=429, reason="QUOTA_EXCEEDED")
    url = SPOTIFY_API_BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {"Authorization": f"Bearer {token}"}
    for attempt in range(3):
        try:
            if method == "PUT":
                return put_json(url, payload or {}, headers)
            return fetch_json_headers(url, headers)
        except SourceError as e:
            if e.status == 429 and e.reason == "QUOTA_EXCEEDED":
                _spotify_quota_blocked.add(path)  # stop; never auto-retry quota
                raise SourceError(_spotify_error_message(e, context), 429, e.reason, e.retry_after) from e
            if e.status == 429 and attempt < 2 and e.retry_after is not None and e.retry_after <= 5:
                time.sleep(max(0, e.retry_after)); continue
            raise SourceError(_spotify_error_message(e, context), e.status, e.reason, e.retry_after) from e

_spotify_app_token = {"value": "", "expires": 0.0}
_spotify_token_lock = threading.Lock()

def spotify_app_token():
    cid, secret = spotify_client_id(), spotify_client_secret()
    if not cid or not secret:
        raise SourceError("Spotify not set up — add Client ID in Settings and SPOTIFY_CLIENT_SECRET in .env "
                          "(Personal app at developer.spotify.com/dashboard; owner Premium required); other sources still work")
    with _spotify_token_lock:
        if _spotify_app_token["value"] and time.time() < _spotify_app_token["expires"] - 60:
            return _spotify_app_token["value"]
        basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
        try:
            d = post_form("https://accounts.spotify.com/api/token",
                          {"grant_type": "client_credentials"},
                          {"Authorization": f"Basic {basic}"})
        except SourceError as e:
            raise SourceError(_spotify_error_message(e, "search") +
                              " Check SPOTIFY_CLIENT_ID/SPOTIFY_CLIENT_SECRET in .env and that the app owner has Premium.",
                              e.status, e.reason, e.retry_after) from e
        token = d.get("access_token") or ""
        if not token:
            raise SourceError("Spotify returned no access token")
        _spotify_app_token.update(value=token, expires=time.time() + int(d.get("expires_in") or 3600))
        return token

def search_spotify(term, limit):
    # Personal spec: q maxLength 250, limit 1..10. Client Credentials = public data only.
    term, limit = str(term)[:250], max(1, min(int(limit), 10))
    key = (term.lower(), limit)
    hit = _spotify_search_cache.get(key)
    if hit and time.time() - hit[0] < 300:
        return [dict(t) for t in hit[1]]
    token = spotify_app_token()
    try:
        d = spotify_api("GET", "/search", token,
                        {"q": term, "type": "track", "limit": limit, "market": "PK"}, context="search")
    except SourceError as e:
        if e.status == 401:
            _spotify_app_token.update(value="", expires=0.0)
        raise
    items = ((d.get("tracks") or {}).get("items") or [])
    rows = [norm_spotify(x) for x in items if x.get("id")]
    _spotify_search_cache[key] = (time.time(), rows)
    if len(_spotify_search_cache) > 64:
        _spotify_search_cache.pop(next(iter(_spotify_search_cache)))
    return [dict(t) for t in rows]

def spotify_pkce_pair():
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge

def spotify_login_url():
    cid = spotify_client_id()
    if not cid:
        raise SourceError("Add Spotify Client ID in Settings first")
    if not spotify_redirect_valid():
        raise SourceError("SPOTIFY_REDIRECT_URI must be HTTPS or a loopback IP with port "
                          "(e.g. http://127.0.0.1:8765/api/spotify/callback) — never localhost or wildcards")
    verifier, challenge = spotify_pkce_pair()
    state = secrets.token_urlsafe(24)
    set_setting("spotify_pkce_verifier", verifier)
    set_setting("spotify_oauth_state", state)
    params = {"response_type": "code", "client_id": cid,
              "scope": SPOTIFY_SCOPES,
              "redirect_uri": spotify_redirect_uri(), "state": state,
              "code_challenge_method": "S256", "code_challenge": challenge}
    return "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode(params)

def _store_spotify_tokens(d):
    if d.get("access_token"):
        set_setting("spotify_access_token", d["access_token"])
        set_setting("spotify_token_expires", str(time.time() + int(d.get("expires_in") or 3600)))
    if d.get("refresh_token"):
        set_setting("spotify_refresh_token", d["refresh_token"])

def spotify_exchange_code(code, state):
    if not code or not state or not secrets.compare_digest(state, get_setting("spotify_oauth_state", "") or ""):
        raise SourceError("Spotify login state mismatch — start Connect Spotify again")
    verifier = get_setting("spotify_pkce_verifier", "") or ""
    if not verifier:
        raise SourceError("Spotify login expired — start Connect Spotify again")
    try:
        d = post_form("https://accounts.spotify.com/api/token",
                  {"grant_type": "authorization_code", "code": code,
                   "redirect_uri": spotify_redirect_uri(), "client_id": spotify_client_id(),
                   "code_verifier": verifier})
    except SourceError as e:
        raise SourceError(_spotify_error_message(e, "profile"), e.status, e.reason, e.retry_after) from e
    _store_spotify_tokens(d)
    set_setting("spotify_pkce_verifier", "")
    set_setting("spotify_oauth_state", "")
    me = spotify_api("GET", "/me", d.get("access_token", ""), context="profile")
    set_setting("spotify_product", me.get("product") or "")
    set_setting("spotify_display_name", me.get("display_name") or "")
    return me

def spotify_user_token():
    token = get_setting("spotify_access_token", "") or ""
    expires = float(get_setting("spotify_token_expires", "0") or 0)
    if token and time.time() < expires - 60:
        return token
    refresh = get_setting("spotify_refresh_token", "") or ""
    if not refresh:
        raise SourceError("Connect Spotify Premium in Settings first")
    try:
        d = post_form("https://accounts.spotify.com/api/token",
                      {"grant_type": "refresh_token", "refresh_token": refresh,
                       "client_id": spotify_client_id()})
    except SourceError as e:
        for k in ("spotify_access_token", "spotify_refresh_token", "spotify_token_expires"):
            set_setting(k, "")
        raise SourceError("Spotify session could not be refreshed — reconnect Spotify in Settings "
                          f"(re-authorization required). {_spotify_error_message(e, 'profile')}",
                          e.status, e.reason, e.retry_after) from e
    _store_spotify_tokens(d)
    if not d.get("access_token"):
        raise SourceError("Spotify refresh returned no access token — reconnect Spotify in Settings")
    return d["access_token"]

def spotify_play(uri, device_id):
    if not re.fullmatch(r"spotify:track:[A-Za-z0-9]{10,64}", uri or ""):
        raise ValueError("Invalid Spotify track URI")
    if not re.fullmatch(r"[A-Za-z0-9_\-]{8,128}", device_id or ""):
        raise ValueError("Spotify player device is not ready yet")
    token = spotify_user_token()
    return spotify_api("PUT", "/me/player/play", token, {"device_id": device_id},
                       {"uris": [uri]}, context="playback")

SEARCHERS = {"spotify": search_spotify, "jamendo": search_jamendo,
             "audius": search_audius, "itunes": search_itunes}

def search_all(term, sources, limit=12, downloadable_only=False):
    """One source failing never blocks the others; failures are named."""
    key = f"search:{term.lower()}:{','.join(sources)}:{limit}:{downloadable_only}"
    # Spotify content is never persisted in the search cache (Developer Terms:
    # store/cache only as strictly necessary). Non-Spotify searches may cache.
    hit = cache_get(key, 3600) if "spotify" not in sources else None
    if hit:
        return hit
    results, errors = [], {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(SEARCHERS[s], term, limit): s for s in sources if s in SEARCHERS}
        for fut, src in futs.items():
            try:
                results += fut.result()
            except SourceError as e:
                errors[src] = str(e)
    seen, deduped = set(), []
    for t in results:  # full tracks before previews of the same song
        k = (t["title"].strip().lower(), t["artist"].strip().lower())
        if k in seen and t["preview"]:
            continue
        seen.add(k)
        deduped.append(t)
    tokens = [w for w in re.split(r"\W+", term.lower()) if len(w) > 2]
    def relevance(t):
        hay = (t["title"] + " " + t["artist"]).lower()
        return -sum(1 for w in tokens if w in hay)
    deduped.sort(key=lambda t: (relevance(t), t["preview"], not t["downloadable"]))
    if downloadable_only:
        deduped = [t for t in deduped if t["downloadable"]]
    out = {"tracks": deduped, "errors": errors, "query": term}
    if deduped and "spotify" not in sources:
        cache_put(key, out)
    return out

# ------------------------------------------------------------ safe download
# Explicit SSRF blocklist. (Not ip.is_private: that also flags 198.18/15
# benchmark and 100.64/10 CGNAT ranges, which some DNS proxies/ISPs return
# for perfectly public hosts — blocking those breaks real downloads.)
_BLOCKED_NETS = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16",
    "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
    "::1/128", "64:ff9b:1::/48", "100::/64", "2001:db8::/32",
    "fc00::/7", "fe80::/10", "ff00::/8")]

def _host_is_public(host):
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if any(ip in net for net in _BLOCKED_NETS):
            return False
    return bool(infos)

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None

def safe_download(url, dest_part, max_bytes=120_000_000):
    """HTTPS only, public hosts only, manual redirects, size cap, sha256."""
    opener = urllib.request.build_opener(_NoRedirect)
    cert_fallback = False
    for _ in range(8):
        parts = urllib.parse.urlparse(url)
        if parts.scheme != "https" or not parts.hostname or not _host_is_public(parts.hostname):
            raise SourceError("Download URL blocked (not a public HTTPS address)")
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            resp = opener.open(req, timeout=30)
        except urllib.error.HTTPError as e:  # subclass of URLError: first
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                continue
            raise SourceError(f"Download failed: HTTP {e.code}") from e
        except (urllib.error.URLError, ssl.SSLError) as e:
            if _is_cert_verify_error(e) and not cert_fallback and ca_bundle_path():
                cert_fallback = True
                opener = urllib.request.build_opener(
                    _NoRedirect,
                    urllib.request.HTTPSHandler(context=verified_ssl_context()))
                continue
            raise SourceError(f"Download failed: {str(e)[:120]}") from e
        # Sniff magic bytes, never trust Content-Type (Jamendo serves MP3
        # as text/html; a hostile server could label anything audio/mpeg).
        first = resp.read(262144)
        if not sniff_audio(first[:16]):
            raise SourceError("Refused download: file is not recognised audio")
        h, total = hashlib.sha256(), 0
        with open(dest_part, "wb") as f:
            chunk = first
            while chunk:
                total += len(chunk)
                if total > max_bytes:
                    raise SourceError("File larger than the 120 MB safety cap")
                h.update(chunk)
                f.write(chunk)
                chunk = resp.read(262144)
        if total < 1024:
            raise SourceError("Downloaded file is suspiciously small — discarded")
        return total, h.hexdigest()
    raise SourceError("Too many redirects")

def safe_filename(name, fallback="track"):
    name = re.sub(r"[^\w\- ]+", "", Path(str(name)).name, flags=re.UNICODE).strip()
    name = re.sub(r"\s+", " ", name)[:80].strip(" .")
    return name or fallback

def esc(s):
    return html.escape(str(s), quote=True)

# --------------------------------------------------------------- library ops
def playlist_dict(con, pid):
    r = con.execute("SELECT * FROM playlists WHERE id=?", (pid,)).fetchone()
    if not r:
        return None
    rows = con.execute(
        "SELECT t.data FROM playlist_tracks pt JOIN tracks t ON t.track_key=pt.track_key "
        "WHERE pt.playlist_id=? ORDER BY pt.position", (pid,)).fetchall()
    tracks = decorate([json.loads(x["data"]) for x in rows])
    return {"id": r["id"], "name": r["name"], "created": r["created"],
            "tracks": tracks, "count": len(tracks),
            "duration": sum(t.get("duration") or 0 for t in tracks)}

def all_playlists():
    with db() as con:
        ids = [r["id"] for r in con.execute("SELECT id FROM playlists ORDER BY created")]
        return [playlist_dict(con, i) for i in ids]

def valid_track(t):
    return (isinstance(t, dict) and isinstance(t.get("id"), str) and ":" in t["id"]
            and isinstance(t.get("title"), str) and len(t["title"]) <= 300
            and t.get("source") in ("spotify", "jamendo", "audius", "itunes", "local", "radio", "podcast"))

def clean_track(t):
    keep = ["id", "source", "source_id", "title", "artist", "album", "duration",
            "artwork", "stream_url", "preview", "downloadable", "download_reason",
            "licence", "genre", "page_url", "playback_kind", "embed_url",
            "spotify_uri", "popularity", "explicit", "isrc"]
    out = {k: t.get(k) for k in keep}
    for k in ("title", "artist", "album", "genre", "licence", "download_reason"):
        out[k] = str(out.get(k) or "")[:300]
    for k in ("artwork", "stream_url", "page_url"):
        v = str(out.get(k) or "")
        out[k] = v if v.startswith(("https://", "http://", "/media/")) else ""
    out["duration"] = max(0, min(int(out.get("duration") or 0), 86400))
    out["preview"] = bool(out.get("preview"))
    # A client claim of "downloadable" is never trusted for the download
    # endpoint (it re-verifies with the source), but keep the badge honest:
    if out["source"] in ("spotify", "itunes", "radio", "podcast"):
        out["downloadable"] = False
    if out["source"] == "spotify":
        # Never trust a client-supplied Spotify stream/embed target.
        sid = str(out.get("source_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9]{10,64}", sid):
            sid = ""
        out["stream_url"] = ""
        out["playback_kind"] = "spotify"
        out["embed_url"] = f"https://open.spotify.com/embed/track/{sid}?utm_source=generator" if sid else ""
        out["spotify_uri"] = f"spotify:track:{sid}" if sid else ""
        out["page_url"] = f"https://open.spotify.com/track/{sid}" if sid else ""
        out["download_reason"] = "Spotify is streaming-only in TuneX — no download button"
        out["popularity"], out["isrc"] = 0, ""  # not stored: strictly-necessary only
    else:
        out["downloadable"] = bool(out.get("downloadable"))
    return out

def do_download(source, source_id):
    """Re-verify rights with the source API, then fetch. Returns download row."""
    if source not in ("jamendo", "audius"):
        raise PermissionError("Downloads are only licensed from Jamendo and Audius. "
                              "Spotify, previews, radio and podcasts stay streaming-only here.")
    track_key = f"{source}:{source_id}"
    with db() as con:
        existing = con.execute("SELECT * FROM downloads WHERE track_key=?", (track_key,)).fetchone()
    if existing:
        return dict(existing), True
    if source == "jamendo":
        cid = jamendo_client_id()
        if not cid:
            raise SourceError("Jamendo client_id not set — add it in Settings")
        d = fetch_json(f"https://api.jamendo.com/v3.0/tracks/?client_id={q(cid)}"
                       f"&format=json&id={q(source_id)}&audioformat=mp32")
        rows = d.get("results") or []
        if not rows:
            raise SourceError("Track not found on Jamendo")
        track = norm_jamendo(rows[0])
        if not rows[0].get("audiodownload_allowed"):
            raise PermissionError("Jamendo says audiodownload_allowed=false for this track — download blocked.")
        url = rows[0].get("audiodownload") or ""
    else:
        d = fetch_json(f"https://api.audius.co/v1/tracks/{q(source_id)}?app_name={APP_NAME}")
        x = d.get("data") or {}
        if not x:
            raise SourceError("Track not found on Audius")
        track = norm_audius(x)
        if not track["downloadable"]:
            raise PermissionError("Audius download not freely allowed for this track "
                                  f"({track['download_reason']}) — download blocked.")
        url = f"https://api.audius.co/v1/tracks/{q(source_id)}/download?app_name={APP_NAME}"
    if not url:
        raise SourceError("Source gave no download URL")
    upsert_track(track)
    fname = safe_filename(f"{track['artist']} - {track['title']}") + ".mp3"
    final = DL_DIR / fname
    if final.exists():
        fname = safe_filename(f"{track['artist']} - {track['title']}") + f"-{uuid.uuid4().hex[:6]}.mp3"
        final = DL_DIR / fname
    part = DL_DIR / (fname + ".part")
    try:
        size, sha = safe_download(url, part)
        part.replace(final)
    except Exception:
        part.unlink(missing_ok=True)
        raise
    licence = (f"{track['title']} — {track['artist']}\nSource: {source} ({track['page_url']})\n"
               f"Licence: {track['licence']}\nDownloaded: {time.strftime('%Y-%m-%d %H:%M')}\n"
               f"SHA-256: {sha}\nKeep this attribution with the file. Personal, non-commercial use "
               f"unless the licence above says otherwise.\n")
    (DL_DIR / (Path(fname).stem + ".licence.txt")).write_text(licence, encoding="utf-8")
    with _lock, db() as con:
        cur = con.execute("INSERT INTO downloads(track_key,filename,licence,size,sha256,downloaded_at) "
                          "VALUES(?,?,?,?,?,?)", (track_key, fname, licence, size, sha, time.time()))
        row = con.execute("SELECT * FROM downloads WHERE id=?", (cur.lastrowid,)).fetchone()
    return dict(row), False

# -------------------------------------------------------------------- lyrics
def fetch_lyrics(title, artist, album, duration):
    key = f"lyrics:{artist.lower()}:{title.lower()}:{duration}"
    hit = cache_get(key, 86400)
    if hit:
        return hit
    out = {"synced": "", "plain": "", "instrumental": False, "found": False}
    params = {"track_name": title, "artist_name": artist}
    if album:
        params["album_name"] = album
    if duration:
        params["duration"] = duration
    try:
        d = fetch_json("https://lrclib.net/api/get?" + urllib.parse.urlencode(params))
        if isinstance(d, dict) and (d.get("syncedLyrics") or d.get("plainLyrics") or d.get("instrumental")):
            out = {"synced": d.get("syncedLyrics") or "", "plain": d.get("plainLyrics") or "",
                   "instrumental": bool(d.get("instrumental")), "found": True}
    except SourceError:
        pass
    if not out["found"]:
        try:
            rows = fetch_json("https://lrclib.net/api/search?q=" + q(f"{artist} {title}"))
            best = None
            for r in rows or []:
                if duration and r.get("duration") and abs(r["duration"] - duration) > 12:
                    continue  # duration guard: never show another song's words
                if r.get("syncedLyrics"):
                    best = r
                    break
                best = best or r
            if best:
                out = {"synced": best.get("syncedLyrics") or "", "plain": best.get("plainLyrics") or "",
                       "instrumental": bool(best.get("instrumental")), "found": True}
        except SourceError:
            pass
    if out["found"]:
        cache_put(key, out)
    return out

# --------------------------------------------------------------------- radio
def fetch_radio(country="", language="", term="", limit=60):
    key = f"radio:{country}:{language}:{term.lower()}:{limit}"
    hit = cache_get(key, 6 * 3600)
    if hit:
        return hit
    base = "https://de1.api.radio-browser.info/json/stations"
    if term:
        url = f"{base}/search?name={q(term)}&limit={limit}&order=votes&reverse=true&hidebroken=true"
    elif language:
        url = f"{base}/bylanguageexact/{q(language)}?limit={limit}&order=votes&reverse=true&hidebroken=true"
    else:
        url = f"{base}/bycountrycodeexact/{q(country or 'PK')}?limit={limit}&order=votes&reverse=true&hidebroken=true"
    rows = fetch_json(url, timeout=15)
    stations = [{
        "stationuuid": r.get("stationuuid"), "name": (r.get("name") or "").strip(),
        "url": r.get("url_resolved") or r.get("url") or "", "favicon": r.get("favicon") or "",
        "tags": r.get("tags") or "", "language": r.get("language") or "",
        "country": r.get("country") or "", "bitrate": r.get("bitrate") or 0,
        "codec": r.get("codec") or "", "votes": r.get("votes") or 0,
        "homepage": r.get("homepage") or "",
    } for r in rows if (r.get("url_resolved") or r.get("url"))]
    out = {"stations": stations}
    if stations:
        cache_put(key, out)
    return out

# ------------------------------------------------------------------ podcasts
def search_podcasts(term, limit=24):
    key = f"pod:{term.lower()}:{limit}"
    hit = cache_get(key, 3600)
    if hit:
        return hit
    d = fetch_json(f"https://itunes.apple.com/search?term={q(term)}&media=podcast"
                   f"&entity=podcast&limit={limit}")
    pods = [{"id": f"podcast:{x.get('collectionId')}", "title": x.get("collectionName") or "",
             "artist": x.get("artistName") or "", "artwork": x.get("artworkUrl600") or x.get("artworkUrl100") or "",
             "feed_url": x.get("feedUrl") or "", "genre": x.get("primaryGenreName") or "",
             "episodes": x.get("trackCount") or 0} for x in d.get("results", []) if x.get("feedUrl")]
    out = {"podcasts": pods}
    if pods:
        cache_put(key, out)
    return out

def podcast_episodes(feed_url, limit=40):
    parts = urllib.parse.urlparse(feed_url)
    if parts.scheme not in ("https", "http") or not parts.hostname or not _host_is_public(parts.hostname):
        raise SourceError("Feed URL blocked (not a public address)")
    req = urllib.request.Request(feed_url, headers={"User-Agent": UA})
    try:
        with urlopen_verified(req, timeout=15) as r:
            raw = r.read(4_000_000)
    except Exception as e:
        raise SourceError(f"Feed fetch failed: {str(e)[:120]}") from e
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise SourceError("Feed is not valid RSS") from e
    eps = []
    for item in root.iter("item"):
        enc = item.find("enclosure")
        if enc is None or not enc.get("url"):
            continue
        def txt(tag):
            el = item.find(tag)
            return (el.text or "").strip() if el is not None and el.text else ""
        dur = txt("{http://www.itunes.com/dtds/podcast-1.0.dtd}duration")
        secs = 0
        if dur.isdigit():
            secs = int(dur)
        elif ":" in dur:
            try:
                bits = [int(b) for b in dur.split(":")]
                secs = bits[-1] + 60 * bits[-2] + (3600 * bits[-3] if len(bits) > 2 else 0)
            except ValueError:
                secs = 0
        eps.append({"title": txt("title") or "Episode", "url": enc.get("url"),
                    "published": txt("pubDate"), "duration": secs,
                    "description": re.sub(r"<[^>]+>", "", txt("description"))[:300]})
        if len(eps) >= limit:
            break
    return eps

# --------------------------------------------------------------- local files
AUDIO_MAGIC = [
    (".mp3", lambda b: b[:3] == b"ID3" or (len(b) > 1 and b[0] == 0xFF and b[1] & 0xE0 == 0xE0)),
    (".wav", lambda b: b[:4] == b"RIFF"),
    (".ogg", lambda b: b[:4] == b"OggS"),
    (".flac", lambda b: b[:4] == b"fLaC"),
    (".m4a", lambda b: b[4:8] == b"ftyp"),
]
def sniff_audio(data):
    for ext, check in AUDIO_MAGIC:
        if check(data):
            return ext
    return None

# -------------------------------------------------------------------- server
class Handler(BaseHTTPRequestHandler):
    server_version = "TuneX/1.2.2"
    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._headers()
        self.end_headers()
        self.wfile.write(body)

    def _headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' https: data:; "
                         "media-src 'self' https: http: blob:; "
                         "connect-src 'self' https://sdk.scdn.co https://api.spotify.com wss://*.spotify.com; "
                         "frame-src https://open.spotify.com; "
                         "style-src 'self' 'unsafe-inline'; script-src 'self' https://sdk.scdn.co; "
                         "frame-ancestors 'none'; base-uri 'self'")

    def read_json(self, cap=1_000_000):
        n = int(self.headers.get("Content-Length") or 0)
        if n > cap:
            raise ValueError("Request too large")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8", "replace") or "{}")

    def do_GET(self):
        try:
            self.route_get()
        except BrokenPipeError:
            pass
        except Exception as e:
            self.send_json({"error": str(e)[:300]}, 500)

    def do_POST(self):
        try:
            self.route_write(self.command)
        except BrokenPipeError:
            pass
        except PermissionError as e:
            self.send_json({"error": str(e)}, 403)
        except (ValueError, SourceError) as e:
            self.send_json({"error": str(e)[:300]}, 400)
        except Exception as e:
            self.send_json({"error": str(e)[:300]}, 500)

    do_PUT = do_POST
    do_DELETE = do_POST

    # -------------------------------------------------------------- GET
    def route_get(self):
        u = urllib.parse.urlparse(self.path)
        path, qs = u.path, urllib.parse.parse_qs(u.query)
        one = lambda k, d="": (qs.get(k) or [d])[0]
        if path in ("/", "/index.html"):
            return self.serve_file(BASE / "static" / "index.html")
        if path.startswith("/static/"):
            name = Path(path).name
            return self.serve_file(BASE / "static" / name)
        if path.startswith("/media/"):
            return self.serve_media(path)
        if path == "/api/art":
            return self.serve_art(one("u"))
        if path == "/api/health":
            return self.send_json({"ok": True, "app": "TuneX",
                                   "jamendo_configured": bool(jamendo_client_id()),
                                   "spotify": spotify_status()})
        if path == "/api/categories":
            return self.send_json({"categories": CATEGORIES, "radio_languages": RADIO_LANGS})
        if path == "/api/home":
            errors, trending = {}, []
            try:
                hit = cache_get("audius:trending", 1800)
                if hit:
                    trending = hit
                else:
                    trending = audius_trending(14)
                    cache_put("audius:trending", trending)
            except SourceError as e:
                errors["audius"] = str(e)
            with db() as con:
                rows = con.execute(
                    "SELECT t.data, MAX(h.played_at) last FROM history h JOIN tracks t "
                    "ON t.track_key=h.track_key GROUP BY h.track_key ORDER BY last DESC LIMIT 14").fetchall()
            return self.send_json({"categories": CATEGORIES, "trending": decorate(trending),
                                   "continue": decorate([json.loads(r["data"]) for r in rows]),
                                   "errors": errors, "jamendo_configured": bool(jamendo_client_id()), "spotify": spotify_status()})
        if path == "/api/search":
            term = one("q").strip()[:120]
            if not term:
                return self.send_json({"error": "Type something to search"}, 400)
            sources = [s for s in one("source", "spotify,jamendo,audius,itunes").split(",") if s in SEARCHERS]
            limit = 6 if get_setting("data_saver") == "1" else 12
            out = search_all(term, sources or list(SEARCHERS), limit,
                             downloadable_only=one("downloadable") == "1")
            out["tracks"] = decorate(out["tracks"])
            return self.send_json(out)
        if path == "/api/category":
            cat = next((c for c in CATEGORIES if c["id"] == one("cat")), None)
            if not cat:
                return self.send_json({"error": "Unknown category"}, 400)
            term = one("term") or cat["terms"][0]
            if term not in cat["terms"]:
                return self.send_json({"error": "Unknown term for this category"}, 400)
            limit = 6 if get_setting("data_saver") == "1" else 10
            out = search_all(term, list(SEARCHERS), limit)
            out["tracks"] = decorate(out["tracks"])
            out["category"] = cat["id"]
            return self.send_json(out)
        if path == "/api/spotify/status":
            return self.send_json(spotify_status())
        if path == "/api/spotify/login":
            try:
                url = spotify_login_url()
            except SourceError as e:
                return self.send_json({"error": str(e)}, 400)
            self.send_response(302)
            self.send_header("Location", url)
            self._headers()
            self.end_headers()
            return
        if path == "/api/spotify/callback":
            try:
                if one("error"):
                    raise SourceError("Spotify authorization was cancelled")
                spotify_exchange_code(one("code"), one("state"))
                target = "/?spotify=connected#settings"
            except Exception as e:
                target = "/?spotify=error&message=" + q(str(e)[:160]) + "#settings"
            self.send_response(302)
            self.send_header("Location", target)
            self._headers()
            self.end_headers()
            return
        if path == "/api/spotify/token":
            try:
                token = spotify_user_token()
            except SourceError as e:
                return self.send_json({"error": str(e), "spotify": spotify_status()}, 401)
            return self.send_json({"access_token": token, "spotify": spotify_status()})
        if path == "/api/lyrics":
            return self.send_json(fetch_lyrics(one("title")[:200], one("artist")[:200],
                                               one("album")[:200], int(one("duration", "0") or 0)))
        if path == "/api/radio":
            try:
                out = fetch_radio(one("country", "PK"), one("language"), one("q").strip()[:80])
            except SourceError as e:
                return self.send_json({"error": f"Radio Browser: {e}", "stations": []}, 502)
            with db() as con:
                favs = {r["stationuuid"] for r in con.execute("SELECT stationuuid FROM radio_favs")}
            for s in out["stations"]:
                s["favourite"] = s["stationuuid"] in favs
            return self.send_json(out)
        if path == "/api/podcasts":
            term = one("q", "urdu podcast").strip()[:120]
            try:
                return self.send_json(search_podcasts(term))
            except SourceError as e:
                return self.send_json({"error": f"iTunes podcasts: {e}", "podcasts": []}, 502)
        if path == "/api/playlists":
            return self.send_json({"playlists": all_playlists()})
        if path == "/api/library":
            with db() as con:
                liked = [json.loads(r["data"]) for r in con.execute(
                    "SELECT t.data FROM liked l JOIN tracks t ON t.track_key=l.track_key ORDER BY l.added DESC")]
                local = [dict(r) for r in con.execute("SELECT * FROM local_files ORDER BY added DESC")]
                hist = [json.loads(r["data"]) for r in con.execute(
                    "SELECT t.data FROM history h JOIN tracks t ON t.track_key=h.track_key "
                    "GROUP BY h.track_key ORDER BY MAX(h.played_at) DESC LIMIT 60")]
            for lf in local:
                lf["track"] = get_track(lf["track_key"])
            return self.send_json({"liked": decorate(liked), "local": local,
                                   "history": decorate(hist), "playlists": all_playlists()})
        if path == "/api/downloads":
            with db() as con:
                rows = [dict(r) for r in con.execute("SELECT * FROM downloads ORDER BY downloaded_at DESC")]
            for r in rows:
                r["track"] = get_track(r["track_key"])
                r["exists"] = (DL_DIR / Path(r["filename"]).name).exists()
            return self.send_json({"downloads": rows,
                                   "total_bytes": sum(r["size"] or 0 for r in rows)})
        if path == "/api/stats":
            with db() as con:
                tot = con.execute("SELECT COUNT(*) plays, COALESCE(SUM(seconds),0) secs FROM history").fetchone()
                top_tracks = con.execute(
                    "SELECT t.data, COUNT(*) n, SUM(h.seconds) secs FROM history h JOIN tracks t "
                    "ON t.track_key=h.track_key GROUP BY h.track_key ORDER BY secs DESC LIMIT 10").fetchall()
                days = con.execute(
                    "SELECT date(played_at,'unixepoch','localtime') d, SUM(seconds) secs, COUNT(*) n "
                    "FROM history WHERE played_at > ? GROUP BY d ORDER BY d",
                    (time.time() - 7 * 86400,)).fetchall()
                counts = {k: con.execute(f"SELECT COUNT(*) c FROM {k}").fetchone()["c"]
                          for k in ("liked", "playlists", "downloads", "local_files")}
            artists = {}
            with db() as con:
                for r in con.execute("SELECT t.data, h.seconds FROM history h JOIN tracks t ON t.track_key=h.track_key"):
                    a = json.loads(r["data"]).get("artist") or "Unknown"
                    artists[a] = artists.get(a, 0) + (r["seconds"] or 0)
            return self.send_json({
                "plays": tot["plays"], "minutes": round(tot["secs"] / 60, 1), "counts": counts,
                "top_tracks": [{"track": json.loads(r["data"]), "plays": r["n"],
                                "minutes": round((r["secs"] or 0) / 60, 1)} for r in top_tracks],
                "top_artists": sorted(({"artist": a, "minutes": round(s / 60, 1)}
                                       for a, s in artists.items()), key=lambda x: -x["minutes"])[:10],
                "days": [{"day": r["d"], "minutes": round((r["secs"] or 0) / 60, 1), "plays": r["n"]}
                         for r in days]})
        if path == "/api/settings":
            cid = jamendo_client_id()
            return self.send_json({
                "jamendo_configured": bool(cid),
                "jamendo_hint": ("••••" + cid[-2:]) if len(cid) > 2 else "",
                "spotify": spotify_status(),
                "theme": get_setting("theme", "dark"),
                "data_saver": get_setting("data_saver", "0") == "1",
                "private_session": get_setting("private_session", "0") == "1"})
        if path == "/api/export":
            with db() as con:
                liked = [json.loads(r["data"]) for r in con.execute(
                    "SELECT t.data FROM liked l JOIN tracks t ON t.track_key=l.track_key")]
                dls = [dict(r) for r in con.execute("SELECT track_key,filename,licence,size,sha256 FROM downloads")]
            return self.send_json({"exported": time.strftime("%Y-%m-%d %H:%M"), "playlists": all_playlists(),
                                   "liked": liked, "downloads": dls,
                                   "note": "No API keys are included in this export."})
        return self.send_json({"error": "Not found"}, 404)

    def serve_file(self, p):
        if not p.exists() or p.parent != (BASE / "static"):
            return self.send_json({"error": "Not found"}, 404)
        body = p.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(p.name)[0] or "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self._headers()
        self.end_headers()
        self.wfile.write(body)

    def serve_art(self, url):
        """Artwork proxy: some source CDNs are flaky/hotlink-hostile.
        Public HTTPS hosts only, image content only, 3 MB cap."""
        parts = urllib.parse.urlparse(url)
        if parts.scheme != "https" or not parts.hostname or not _host_is_public(parts.hostname):
            return self.send_json({"error": "Artwork URL blocked"}, 400)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urlopen_verified(req, timeout=10) as r:
                ctype = (r.headers.get("Content-Type") or "").lower()
                if not ctype.startswith("image/"):
                    return self.send_json({"error": "Not an image"}, 400)
                body = r.read(3_000_000)
        except Exception:
            return self.send_json({"error": "Artwork unavailable"}, 502)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self._headers()
        self.end_headers()
        self.wfile.write(body)

    def serve_media(self, path):
        parts = path.strip("/").split("/")
        if len(parts) != 3 or parts[0] != "media" or parts[1] not in ("download", "local") \
                or not parts[2].isdigit():
            return self.send_json({"error": "Not found"}, 404)
        table, folder = ("downloads", DL_DIR) if parts[1] == "download" else ("local_files", LOCAL_DIR)
        with db() as con:
            row = con.execute(f"SELECT filename FROM {table} WHERE id=?", (int(parts[2]),)).fetchone()
        if not row:
            return self.send_json({"error": "Not found"}, 404)
        # Filename comes from our own DB and is re-based: no traversal possible.
        f = folder / Path(row["filename"]).name
        if not f.exists():
            return self.send_json({"error": "File missing on disk"}, 404)
        size = f.stat().st_size
        start, end, code = 0, size - 1, 200
        rng = self.headers.get("Range", "")
        m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
        if m:
            if m.group(1):
                start = int(m.group(1))
            if m.group(2):
                end = min(int(m.group(2)), size - 1)
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "audio/mpeg")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self._headers()
        self.end_headers()
        with open(f, "rb") as fh:
            fh.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = fh.read(min(262144, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    # ------------------------------------------------------------ writes
    def route_write(self, method):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/local/upload" and method == "POST":
            return self.upload_local()
        body = self.read_json() if method in ("POST", "PUT") else {}

        if path == "/api/playlists" and method == "POST":
            name = str(body.get("name") or "").strip()[:80]
            if not name:
                raise ValueError("Playlist name is empty")
            try:
                with _lock, db() as con:
                    cur = con.execute("INSERT INTO playlists(name,name_norm,created) VALUES(?,?,?)",
                                      (name, name.lower(), time.time()))
                    pid = cur.lastrowid
            except sqlite3.IntegrityError:
                return self.send_json({"error": f"A playlist named “{name}” already exists"}, 409)
            with db() as con:
                return self.send_json({"playlist": playlist_dict(con, pid)}, 201)

        m = re.match(r"^/api/playlists/(\d+)(/tracks|/reorder|/duplicate)?$", path)
        if m:
            pid, sub = int(m.group(1)), m.group(2) or ""
            with db() as con:
                exists = con.execute("SELECT id FROM playlists WHERE id=?", (pid,)).fetchone()
            if not exists:
                return self.send_json({"error": "Playlist not found"}, 404)
            if not sub and method == "PUT":
                name = str(body.get("name") or "").strip()[:80]
                if not name:
                    raise ValueError("Playlist name is empty")
                try:
                    with _lock, db() as con:
                        con.execute("UPDATE playlists SET name=?, name_norm=? WHERE id=?",
                                    (name, name.lower(), pid))
                except sqlite3.IntegrityError:
                    return self.send_json({"error": f"A playlist named “{name}” already exists"}, 409)
            elif not sub and method == "DELETE":
                with _lock, db() as con:
                    con.execute("DELETE FROM playlist_tracks WHERE playlist_id=?", (pid,))
                    con.execute("DELETE FROM playlists WHERE id=?", (pid,))
                return self.send_json({"ok": True})
            elif sub == "/duplicate" and method == "POST":
                with db() as con:
                    src = playlist_dict(con, pid)
                base_name, name, i = src["name"] + " copy", src["name"] + " copy", 2
                while True:
                    try:
                        with _lock, db() as con:
                            cur = con.execute("INSERT INTO playlists(name,name_norm,created) VALUES(?,?,?)",
                                              (name, name.lower(), time.time()))
                            new_id = cur.lastrowid
                            for pos, t in enumerate(src["tracks"]):
                                con.execute("INSERT INTO playlist_tracks VALUES(?,?,?)", (new_id, t["id"], pos))
                        break
                    except sqlite3.IntegrityError:
                        name = f"{base_name} {i}"
                        i += 1
                with db() as con:
                    return self.send_json({"playlist": playlist_dict(con, new_id)}, 201)
            elif sub == "/tracks" and method == "POST":
                track = body.get("track") or {}
                if not valid_track(track):
                    raise ValueError("Invalid track")
                track = clean_track(track)
                upsert_track(track)
                with _lock, db() as con:
                    pos = con.execute("SELECT COALESCE(MAX(position),-1)+1 p FROM playlist_tracks "
                                      "WHERE playlist_id=?", (pid,)).fetchone()["p"]
                    try:
                        con.execute("INSERT INTO playlist_tracks VALUES(?,?,?)", (pid, track["id"], pos))
                    except sqlite3.IntegrityError:
                        return self.send_json({"error": "Already in this playlist — not duplicated"}, 409)
            elif sub == "/tracks" and method == "DELETE":
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                key = (qs.get("track_id") or [""])[0]
                with _lock, db() as con:
                    con.execute("DELETE FROM playlist_tracks WHERE playlist_id=? AND track_key=?", (pid, key))
                    rows = con.execute("SELECT track_key FROM playlist_tracks WHERE playlist_id=? "
                                       "ORDER BY position", (pid,)).fetchall()
                    for pos, r in enumerate(rows):
                        con.execute("UPDATE playlist_tracks SET position=? WHERE playlist_id=? AND track_key=?",
                                    (pos, pid, r["track_key"]))
            elif sub == "/reorder" and method == "POST":
                order = body.get("order") or []
                if not isinstance(order, list) or not all(isinstance(x, str) for x in order):
                    raise ValueError("Invalid order")
                with _lock, db() as con:
                    current = {r["track_key"] for r in con.execute(
                        "SELECT track_key FROM playlist_tracks WHERE playlist_id=?", (pid,))}
                    if set(order) != current or len(order) != len(current):
                        raise ValueError("Order must list every track in the playlist exactly once")
                    for pos, key in enumerate(order):
                        con.execute("UPDATE playlist_tracks SET position=? WHERE playlist_id=? AND track_key=?",
                                    (pos, pid, key))
            else:
                return self.send_json({"error": "Method not allowed"}, 405)
            with db() as con:
                return self.send_json({"playlist": playlist_dict(con, pid)})

        if path == "/api/liked/toggle" and method == "POST":
            track = body.get("track") or {}
            if not valid_track(track):
                raise ValueError("Invalid track")
            track = clean_track(track)
            upsert_track(track)
            with _lock, db() as con:
                if con.execute("SELECT 1 FROM liked WHERE track_key=?", (track["id"],)).fetchone():
                    con.execute("DELETE FROM liked WHERE track_key=?", (track["id"],))
                    liked = False
                else:
                    con.execute("INSERT INTO liked VALUES(?,?)", (track["id"], time.time()))
                    liked = True
            return self.send_json({"liked": liked})

        if path == "/api/history" and method == "POST":
            if get_setting("private_session") == "1":
                return self.send_json({"ok": True, "private": True})
            track = body.get("track") or {}
            if not valid_track(track):
                raise ValueError("Invalid track")
            track = clean_track(track)
            upsert_track(track)
            secs = max(0.0, min(float(body.get("seconds") or 0), 3600))
            with _lock, db() as con:
                con.execute("INSERT INTO history(track_key,seconds,played_at) VALUES(?,?,?)",
                            (track["id"], secs, time.time()))
            return self.send_json({"ok": True})
        if path == "/api/history" and method == "DELETE":
            with _lock, db() as con:
                con.execute("DELETE FROM history")
            return self.send_json({"ok": True})

        if path == "/api/downloads" and method == "POST":
            source = str(body.get("source") or "")
            source_id = str(body.get("source_id") or "")
            if not re.fullmatch(r"[\w\-]{1,64}", source_id):
                raise ValueError("Invalid track id")
            row, existed = do_download(source, source_id)
            row["track"] = get_track(row["track_key"])
            return self.send_json({"download": row, "already": existed}, 200 if existed else 201)
        m = re.match(r"^/api/downloads/(\d+)$", path)
        if m and method == "DELETE":
            with _lock, db() as con:
                row = con.execute("SELECT filename FROM downloads WHERE id=?", (int(m.group(1)),)).fetchone()
                if not row:
                    return self.send_json({"error": "Download not found"}, 404)
                con.execute("DELETE FROM downloads WHERE id=?", (int(m.group(1)),))
            (DL_DIR / Path(row["filename"]).name).unlink(missing_ok=True)
            (DL_DIR / (Path(row["filename"]).stem + ".licence.txt")).unlink(missing_ok=True)
            return self.send_json({"ok": True})

        m = re.match(r"^/api/local/(\d+)$", path)
        if m and method == "DELETE":
            with _lock, db() as con:
                row = con.execute("SELECT filename FROM local_files WHERE id=?", (int(m.group(1)),)).fetchone()
                if not row:
                    return self.send_json({"error": "Local file not found"}, 404)
                con.execute("DELETE FROM local_files WHERE id=?", (int(m.group(1)),))
            (LOCAL_DIR / Path(row["filename"]).name).unlink(missing_ok=True)
            return self.send_json({"ok": True})

        if path == "/api/radio/favourite" and method == "POST":
            st = body.get("station") or {}
            uuid_ = str(st.get("stationuuid") or "")
            if not re.fullmatch(r"[\w\-]{8,64}", uuid_):
                raise ValueError("Invalid station")
            with _lock, db() as con:
                if con.execute("SELECT 1 FROM radio_favs WHERE stationuuid=?", (uuid_,)).fetchone():
                    con.execute("DELETE FROM radio_favs WHERE stationuuid=?", (uuid_,))
                    fav = False
                else:
                    con.execute("INSERT INTO radio_favs VALUES(?,?,?)",
                                (uuid_, json.dumps(st)[:4000], time.time()))
                    fav = True
            return self.send_json({"favourite": fav})

        if path == "/api/podcasts/feed" and method == "POST":
            eps = podcast_episodes(str(body.get("feed_url") or ""))
            return self.send_json({"episodes": eps})

        if path == "/api/settings" and method == "PUT":
            if "jamendo_client_id" in body:
                cid = str(body["jamendo_client_id"] or "").strip()
                if cid and not re.fullmatch(r"[\w\-]{4,64}", cid):
                    raise ValueError("That does not look like a Jamendo client_id")
                set_setting("jamendo_client_id", cid)
                with _lock, db() as con:
                    con.execute("DELETE FROM api_cache WHERE key LIKE 'search:%'")
            if body.get("spotify_client_secret"):
                raise ValueError("Spotify Client Secret is never accepted in the browser — "
                                 "put SPOTIFY_CLIENT_SECRET in the .env file beside app.py and restart TuneX")
            if "spotify_client_id" in body:
                if "spotify_client_id" in body:
                    scid = str(body["spotify_client_id"] or "").strip()
                    if scid and not re.fullmatch(r"[A-Za-z0-9_\-]{10,80}", scid):
                        raise ValueError("That does not look like a Spotify Client ID")
                    set_setting("spotify_client_id", scid)
                _spotify_app_token.update(value="", expires=0.0)
                with _lock, db() as con:
                    con.execute("DELETE FROM api_cache WHERE key LIKE 'search:%'")
            if "theme" in body:
                if body["theme"] not in ("dark", "light"):
                    raise ValueError("Theme must be dark or light")
                set_setting("theme", body["theme"])
            for k in ("data_saver", "private_session"):
                if k in body:
                    set_setting(k, "1" if body[k] else "0")
            return self.send_json({"ok": True})
        if path == "/api/settings/test-spotify" and method == "POST":
            try:
                tracks = search_spotify("punjabi", 1)
                return self.send_json({"ok": True, "message": f"Spotify answered ({len(tracks)} test track). Search is on; playback uses Embed/Premium SDK."})
            except SourceError as e:
                return self.send_json({"ok": False, "message": str(e)})
        if path == "/api/spotify/logout" and method == "POST":
            for k in ("spotify_access_token", "spotify_refresh_token", "spotify_token_expires",
                      "spotify_product", "spotify_display_name", "spotify_pkce_verifier", "spotify_oauth_state"):
                set_setting(k, "")
            return self.send_json({"ok": True, "spotify": spotify_status()})
        if path == "/api/spotify/play" and method == "POST":
            try:
                spotify_play(str(body.get("uri") or ""), str(body.get("device_id") or ""))
            except SourceError as e:
                return self.send_json({"error": str(e)}, 502)
            return self.send_json({"ok": True})
        if path == "/api/settings/test-jamendo" and method == "POST":
            try:
                tracks = search_jamendo("punjabi", 1)
                return self.send_json({"ok": True, "message": f"Jamendo answered ({len(tracks)} test track)."})
            except SourceError as e:
                return self.send_json({"ok": False, "message": str(e)})
        return self.send_json({"error": "Not found"}, 404)

    def upload_local(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 60_000_000:
            return self.send_json({"error": "File must be between 1 byte and 60 MB"}, 400)
        raw_name = urllib.parse.unquote(self.headers.get("X-Filename", "upload.mp3"))
        data = self.rfile.read(n)
        ext = sniff_audio(data[:16])
        if not ext:
            return self.send_json({"error": "Not a recognised audio file (MP3, M4A, OGG, WAV, FLAC only)"}, 400)
        title = safe_filename(Path(raw_name).stem, "Local track")
        fname = f"{uuid.uuid4().hex[:10]}-{title}{ext}"
        (LOCAL_DIR / fname).write_bytes(data)
        track_key = f"local:{uuid.uuid4().hex[:12]}"
        with _lock, db() as con:
            cur = con.execute("INSERT INTO local_files(track_key,filename,title,size,added) VALUES(?,?,?,?,?)",
                              (track_key, fname, title, len(data), time.time()))
            lid = cur.lastrowid
        track = {"id": track_key, "source": "local", "source_id": str(lid), "title": title,
                 "artist": "Local file", "album": "", "duration": 0, "artwork": "",
                 "stream_url": f"/media/local/{lid}", "preview": False, "downloadable": False,
                 "download_reason": "Already on this computer", "licence": "Your own file",
                 "genre": "", "page_url": ""}
        upsert_track(track)
        return self.send_json({"track": track, "local_id": lid}, 201)

def main():
    init_db()
    port = int(os.environ.get("PORT", "8765"))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"TuneX is running at {url}  (Ctrl+C to stop)", flush=True)
    if not os.environ.get("TUNEX_NO_BROWSER"):
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nTuneX stopped.")

if __name__ == "__main__":
    main()
