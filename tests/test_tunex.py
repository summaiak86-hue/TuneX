#!/usr/bin/env python3
"""TuneX attack + behaviour tests. Run: python -m unittest discover -s tests -v
Uses a temp data dir and a local HTTP server; external APIs are mocked."""
import io, json, ssl, urllib.parse, os, sys, tempfile, threading, unittest, urllib.error, urllib.request
from pathlib import Path
from unittest import mock

TMP = tempfile.mkdtemp(prefix="tunex-test-")
os.environ["TUNEX_DATA"] = TMP
os.environ["TUNEX_NO_BROWSER"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402

TRACK = {"id": "audius:abc", "source": "audius", "source_id": "abc", "title": "Test <Song>",
         "artist": "Tester", "album": "", "duration": 180, "artwork": "",
         "stream_url": "https://api.audius.co/v1/tracks/abc/stream", "preview": False,
         "downloadable": True, "download_reason": "", "licence": "test", "genre": "", "page_url": ""}

class Server:
    @classmethod
    def start(cls):
        app.init_db()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
    @classmethod
    def req(cls, path, method="GET", body=None, headers=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        r = urllib.request.Request(f"http://127.0.0.1:{cls.port}{path}", data=data, method=method,
                                   headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

class TuneXTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Server.start()

    # ---------------------------------------------------------- playlists
    def test_playlist_crud_duplicate_and_dedupe(self):
        code, d = Server.req("/api/playlists", "POST", {"name": "Mix One"})
        self.assertEqual(code, 201); pid = d["playlist"]["id"]
        code, d = Server.req("/api/playlists", "POST", {"name": "mix one"})  # duplicate, any case
        self.assertEqual(code, 409)
        code, _ = Server.req(f"/api/playlists/{pid}/tracks", "POST", {"track": TRACK})
        self.assertEqual(code, 200)
        code, d = Server.req(f"/api/playlists/{pid}/tracks", "POST", {"track": TRACK})
        self.assertEqual(code, 409)  # same track twice = no duplicate
        code, d = Server.req(f"/api/playlists/{pid}/duplicate", "POST", {})
        self.assertEqual(code, 201); self.assertEqual(d["playlist"]["count"], 1)
        code, d = Server.req(f"/api/playlists/{pid}", "PUT", {"name": "Renamed"})
        self.assertEqual(d["playlist"]["name"], "Renamed")
        code, _ = Server.req(f"/api/playlists/{pid}/reorder", "POST", {"order": ["audius:nope"]})
        self.assertEqual(code, 400)  # reorder must list every track exactly once
        code, _ = Server.req(f"/api/playlists/{pid}", "DELETE")
        self.assertEqual(code, 200)

    def test_queue_like_history_stats(self):
        code, d = Server.req("/api/liked/toggle", "POST", {"track": TRACK})
        self.assertTrue(d["liked"])
        code, d = Server.req("/api/liked/toggle", "POST", {"track": TRACK})
        self.assertFalse(d["liked"])
        Server.req("/api/history", "POST", {"track": TRACK, "seconds": 120})
        code, d = Server.req("/api/stats")
        self.assertGreaterEqual(d["minutes"], 2)
        self.assertTrue(any(x["track"]["id"] == TRACK["id"] for x in d["top_tracks"]))

    # ---------------------------------------------------- download rights
    def test_download_preview_and_forged_blocked(self):
        code, d = Server.req("/api/downloads", "POST", {"source": "itunes", "source_id": "123"})
        self.assertEqual(code, 403)
        code, d = Server.req("/api/downloads", "POST", {"source": "radio", "source_id": "xyz"})
        self.assertEqual(code, 403)
        code, d = Server.req("/api/downloads", "POST",
                             {"source": "spotify", "source_id": "4uLU6hMCjMI75M1A2tKUQC"})
        self.assertEqual(code, 403)  # Spotify never downloads, even forged
        code, d = Server.req("/api/downloads", "POST", {"source": "audius", "source_id": "../../etc/passwd"})
        self.assertEqual(code, 400)

    def test_download_non_allowed_audius_blocked(self):
        fake = {"data": {"id": "abc", "title": "T", "duration": 10, "is_downloadable": False,
                         "user": {"name": "A"}, "artwork": {}, "permalink": "/a/t"}}
        with mock.patch.object(app, "fetch_json", return_value=fake):
            with self.assertRaises(PermissionError):
                app.do_download("audius", "abc")

    def test_download_non_allowed_jamendo_blocked(self):
        fake = {"results": [{"id": 9, "name": "T", "artist_name": "A", "duration": 10,
                             "audio": "https://x/y.mp3", "audiodownload_allowed": False,
                             "audiodownload": "https://x/y.mp3", "license_ccurl": "cc"}]}
        with mock.patch.object(app, "jamendo_client_id", return_value="testid"), \
             mock.patch.object(app, "fetch_json", return_value=fake):
            with self.assertRaises(PermissionError):
                app.do_download("jamendo", "9")

    def test_download_gated_audius_blocked(self):
        # is_downloadable=true but USDC-gated: access.download=false
        fake = {"data": {"id": "g1", "title": "T", "duration": 10, "is_downloadable": True,
                         "download_conditions": {"usdc_purchase": {"price": 100}},
                         "access": {"stream": True, "download": False},
                         "user": {"name": "A"}, "artwork": {}, "permalink": "/a/t"}}
        self.assertFalse(app.norm_audius(fake["data"])["downloadable"])
        with mock.patch.object(app, "fetch_json", return_value=fake):
            with self.assertRaises(PermissionError):
                app.do_download("audius", "g1")

    def test_download_allowed_saves_file_and_licence_idempotent(self):
        fake = {"data": {"id": "dl1", "title": "Free Song", "duration": 10, "is_downloadable": True,
                         "user": {"name": "Artist"}, "artwork": {}, "permalink": "/a/free"}}
        def fake_dl(url, dest, max_bytes=0):
            Path(dest).write_bytes(b"ID3" + b"\x00" * 5000)
            return 5003, "deadbeef"
        with mock.patch.object(app, "fetch_json", return_value=fake), \
             mock.patch.object(app, "safe_download", side_effect=fake_dl):
            row, existed = app.do_download("audius", "dl1")
            self.assertFalse(existed)
            row2, existed2 = app.do_download("audius", "dl1")
            self.assertTrue(existed2); self.assertEqual(row["id"], row2["id"])
        self.assertTrue((app.DL_DIR / row["filename"]).exists())
        licence = app.DL_DIR / (Path(row["filename"]).stem + ".licence.txt")
        self.assertIn("Free Song", licence.read_text())
        self.assertIn("deadbeef", licence.read_text())

    def test_safe_download_rejects_private_and_http(self):
        with self.assertRaises(app.SourceError):
            app.safe_download("http://example.com/x.mp3", Path(TMP) / "a.part")
        with self.assertRaises(app.SourceError):
            app.safe_download("https://127.0.0.1/x.mp3", Path(TMP) / "a.part")

    # --------------------------------------------------------- XSS / paths
    def test_xss_escaped_and_frontend_textcontent_only(self):
        self.assertEqual(app.esc('<script>alert(1)</script>'),
                         "&lt;script&gt;alert(1)&lt;/script&gt;")
        js = (Path(app.BASE) / "static" / "app.js").read_text()
        self.assertNotIn(".innerHTML", js)  # data only ever via textContent
        evil = dict(TRACK, id="audius:evil", title='<img src=x onerror=alert(1)>')
        code, _ = Server.req("/api/liked/toggle", "POST", {"track": evil})
        self.assertEqual(code, 200)
        code, d = Server.req("/api/library")
        titles = [t["title"] for t in d["liked"]]
        self.assertIn('<img src=x onerror=alert(1)>', titles)  # stored as data, rendered as text

    def test_path_traversal_blocked(self):
        for path in ["/static/../app.py", "/static/%2e%2e/app.py", "/media/download/..%2f..%2fapp.py",
                     "/media/local/1/../../app.py", "/api/downloads/abc"]:
            try:
                code, _ = Server.req(path)
            except Exception:
                code = 0
            self.assertIn(code, (400, 404, 405), path)
        self.assertEqual(app.safe_filename("../../etc/passwd"), "passwd")
        self.assertNotIn("/", app.safe_filename("a/b\\c:d"))

    def test_local_upload_sniffing_and_traversal_name(self):
        code, d = Server.req("/api/local/upload", "POST", raw=b"not audio at all",
                             headers={"X-Filename": "evil.mp3"})
        self.assertEqual(code, 400)
        code, d = Server.req("/api/local/upload", "POST", raw=b"ID3" + b"\x00" * 2000,
                             headers={"X-Filename": "..%2f..%2fMy%20Song.mp3"})
        self.assertEqual(code, 201)
        self.assertTrue(d["track"]["stream_url"].startswith("/media/local/"))
        code, _ = Server.req("/api/local/" + d["track"]["source_id"], "DELETE")
        self.assertEqual(code, 200)

    def test_settings_key_never_exported(self):
        Server.req("/api/settings", "PUT", {"jamendo_client_id": "secretkey123"})
        code, d = Server.req("/api/settings")
        self.assertNotIn("secretkey123", json.dumps(d))
        code, d = Server.req("/api/export")
        self.assertNotIn("secretkey123", json.dumps(d))
        Server.req("/api/settings", "PUT", {"jamendo_client_id": ""})

    def test_categories_six_languages(self):
        code, d = Server.req("/api/categories")
        ids = [c["id"] for c in d["categories"]]
        self.assertEqual(ids, ["punjabi", "urdu", "pashto", "turkish", "arabic", "english"])
        for c in d["categories"]:
            self.assertGreaterEqual(len(c["terms"]), 5)

    def test_art_proxy_ssrf_blocked(self):
        for u in ["https://127.0.0.1/x.jpg", "https://192.168.1.1/x.jpg", "http://example.com/x.jpg"]:
            code, _ = Server.req("/api/art?u=" + urllib.parse.quote(u, safe=""))
            self.assertEqual(code, 400, u)

    def test_health_and_home_shape(self):
        code, d = Server.req("/api/health")
        self.assertTrue(d["ok"])
        code, d = Server.req("/api/search")  # empty query rejected, not a crash
        self.assertEqual(code, 400)



class SpotifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not hasattr(Server, "port"):
            Server.start()
        else:
            app.init_db()
    def test_norm_spotify_stream_only_no_stream_url(self):
        t = app.norm_spotify({"id": "4uLU6hMCjMI75M1A2tKUQC", "name": "Song",
            "artists": [{"name": "Artist"}], "album": {"name": "Album", "images": [{"url": "https://i.scdn.co/x.jpg"}]},
            "duration_ms": 213000, "uri": "spotify:track:4uLU6hMCjMI75M1A2tKUQC",
            "external_urls": {"spotify": "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC"},
            "popularity": 90, "external_ids": {"isrc": "ABC123"}})
        self.assertEqual(t["source"], "spotify")
        self.assertFalse(t["downloadable"])
        self.assertEqual(t["stream_url"], "")
        self.assertIn("/embed/track/4uLU6hMCjMI75M1A2tKUQC", t["embed_url"])

    def test_clean_spotify_forgery_neutralised(self):
        evil = {"id": "spotify:4uLU6hMCjMI75M1A2tKUQC", "source": "spotify",
                "source_id": "4uLU6hMCjMI75M1A2tKUQC", "title": "S", "artist": "A",
                "stream_url": "https://evil.example/rip.mp3", "downloadable": True,
                "embed_url": "https://evil.example/embed", "spotify_uri": "spotify:track:evil"}
        t = app.clean_track(evil)
        self.assertFalse(t["downloadable"])
        self.assertEqual(t["stream_url"], "")
        self.assertTrue(t["embed_url"].startswith("https://open.spotify.com/embed/track/"))
        self.assertEqual(t["spotify_uri"], "spotify:track:4uLU6hMCjMI75M1A2tKUQC")

    def test_spotify_search_client_credentials_mocked(self):
        app._spotify_app_token.update(value="", expires=0)
        fake_token = {"access_token": "apptoken", "expires_in": 3600}
        fake_search = {"tracks": {"items": [{"id": "4uLU6hMCjMI75M1A2tKUQC", "name": "Song",
            "artists": [{"name": "Artist"}], "album": {"name": "", "images": []},
            "duration_ms": 1000, "uri": "spotify:track:4uLU6hMCjMI75M1A2tKUQC"}]}}
        with mock.patch.object(app, "spotify_client_id", return_value="cid1234567890"), \
             mock.patch.object(app, "spotify_client_secret", return_value="secret1234567890"), \
             mock.patch.object(app, "post_form", return_value=fake_token) as pf, \
             mock.patch.object(app, "fetch_json_headers", return_value=fake_search) as fj:
            rows = app.search_spotify("punjabi", 5)
        self.assertEqual(rows[0]["source"], "spotify")
        self.assertIn("client_credentials", str(pf.call_args))
        self.assertIn("market=PK", fj.call_args[0][0])

    def test_spotify_unconfigured_named_not_fatal(self):
        with mock.patch.object(app, "spotify_client_id", return_value=""), \
             mock.patch.object(app, "spotify_client_secret", return_value=""):
            with self.assertRaises(app.SourceError) as cm:
                app.search_spotify("x", 1)
        self.assertIn("Settings", str(cm.exception))

    def test_spotify_pkce_and_login_url(self):
        verifier, challenge = app.spotify_pkce_pair()
        self.assertGreaterEqual(len(verifier), 43)
        self.assertNotIn("=", challenge)
        with mock.patch.object(app, "spotify_client_id", return_value="cid1234567890"):
            url = app.spotify_login_url()
        self.assertIn("code_challenge_method=S256", url)
        self.assertIn("streaming", urllib.parse.unquote(url))
        self.assertIn("/api/spotify/callback", urllib.parse.unquote(url))

    def test_spotify_exchange_state_mismatch_blocked(self):
        app.set_setting("spotify_oauth_state", "expected-state")
        with self.assertRaises(app.SourceError):
            app.spotify_exchange_code("code", "wrong-state")

    def test_spotify_play_validation(self):
        with self.assertRaises(ValueError):
            app.spotify_play("https://evil.example/x.mp3", "device123456")
        with self.assertRaises(ValueError):
            app.spotify_play("spotify:track:4uLU6hMCjMI75M1A2tKUQC", "../evil")

    def test_spotify_secret_never_in_settings_or_export(self):
        # Secret via browser is rejected outright; it belongs in .env only.
        code, d = Server.req("/api/settings", "PUT", {"spotify_client_id": "spotifycid12345",
                                            "spotify_client_secret": "spotifysecret67890"})
        self.assertEqual(code, 400)
        self.assertIn(".env", d["error"])
        Server.req("/api/settings", "PUT", {"spotify_client_id": "spotifycid12345"})
        code, d = Server.req("/api/settings")
        self.assertNotIn("spotifysecret67890", json.dumps(d))
        self.assertNotIn("spotifycid12345", json.dumps(d))
        self.assertEqual(d["spotify"]["tier"], "Personal")
        self.assertEqual(d["spotify"]["allowlist_max_users"], 5)
        self.assertTrue(d["spotify"]["owner_premium_required"])
        code, d = Server.req("/api/export")
        self.assertNotIn("spotifysecret67890", json.dumps(d))
        Server.req("/api/settings", "PUT", {"spotify_client_id": ""})

    def test_spotify_personal_spec_limits_and_scopes(self):
        app._spotify_app_token.update(value="tok", expires=9999999999)
        app._spotify_search_cache.clear()
        with mock.patch.object(app, "spotify_app_token", return_value="tok"), \
             mock.patch.object(app, "fetch_json_headers", return_value={"tracks": {"items": []}}) as fj:
            app.search_spotify("x" * 300, 50)
        url = fj.call_args[0][0]
        self.assertIn("limit=10", url)               # Personal spec maximum
        self.assertNotIn("x" * 251, urllib.parse.unquote(url))  # q maxLength 250
        with mock.patch.object(app, "spotify_client_id", return_value="cid1234567890"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(app.spotify_login_url()).query)
        self.assertEqual(q["scope"][0],
                         "streaming user-read-email user-read-private user-modify-playback-state")
        self.assertNotIn("user-read-playback-state", q["scope"][0])

    def test_spotify_endpoint_allowlist_and_redirect_rules(self):
        with self.assertRaises(app.SourceError):
            app.spotify_api("GET", "/browse/new-releases", "tok")
        self.assertTrue(app.spotify_redirect_valid("http://127.0.0.1:8765/api/spotify/callback"))
        self.assertTrue(app.spotify_redirect_valid("https://example.com/callback"))
        self.assertFalse(app.spotify_redirect_valid("http://localhost:8765/callback"))
        self.assertFalse(app.spotify_redirect_valid("http://127.0.0.1/callback"))  # no port
        self.assertFalse(app.spotify_redirect_valid("https://*.example.com/callback"))

    def test_spotify_429_quota_stops_no_retry_and_403_causes(self):
        app._spotify_quota_blocked.discard("/search")
        quota = app.SourceError("HTTP 429", status=429, reason="QUOTA_EXCEEDED", retry_after=60)
        with mock.patch.object(app, "fetch_json_headers", side_effect=quota) as fj:
            with self.assertRaises(app.SourceError) as cm:
                app.spotify_api("GET", "/search", "tok", {"q": "x", "type": "track"})
            self.assertEqual(fj.call_count, 1)  # never auto-retried
            with self.assertRaises(app.SourceError):
                app.spotify_api("GET", "/search", "tok", {"q": "y", "type": "track"})
            self.assertEqual(fj.call_count, 1)  # endpoint stopped
        self.assertIn("will not retry automatically", str(cm.exception))
        app._spotify_quota_blocked.discard("/search")
        msg = app._spotify_error_message(app.SourceError("HTTP 403", status=403), "playback")
        for word in ("allowlist", "owner", "Premium", "scope"):
            self.assertIn(word, msg)

    def test_spotify_429_retry_after_short_wait(self):
        err = app.SourceError("HTTP 429", status=429, reason="", retry_after=0)
        with mock.patch.object(app, "fetch_json_headers",
                               side_effect=[err, {"tracks": {"items": []}}]) as fj, \
             mock.patch.object(app.time, "sleep") as sl:
            app.spotify_api("GET", "/search", "tok", {"q": "x", "type": "track"})
        self.assertEqual(fj.call_count, 2); sl.assert_called()

    def test_spotify_refresh_failure_clears_and_reauthorizes(self):
        app.set_setting("spotify_access_token", "old")
        app.set_setting("spotify_token_expires", "0")
        app.set_setting("spotify_refresh_token", "refresh123")
        with mock.patch.object(app, "post_form",
                               side_effect=app.SourceError("HTTP 401", status=401)):
            with self.assertRaises(app.SourceError) as cm:
                app.spotify_user_token()
        self.assertIn("reconnect", str(cm.exception).lower())
        self.assertEqual(app.get_setting("spotify_refresh_token"), "")

    def test_spotify_search_not_persisted_in_cache(self):
        with mock.patch.object(app, "search_spotify", return_value=[app.norm_spotify(
                {"id": "4uLU6hMCjMI75M1A2tKUQC", "name": "Song", "artists": [{"name": "A"}],
                 "album": {"name": "", "images": []}, "duration_ms": 1000})]):
            app.search_all("cachetestterm", ["spotify"], 5)
        self.assertIsNone(app.cache_get("search:cachetestterm:spotify:5:False", 3600))

    def test_frontend_no_download_button_unless_licensed(self):
        js = (Path(app.BASE) / "static" / "app.js").read_text()
        self.assertIn("No download button at all where download is not licensed", js)
        self.assertIn("spotify,jamendo,audius,itunes", js)
        html = (Path(app.BASE) / "static" / "index.html").read_text()
        self.assertIn('data-source="spotify"', html)
        self.assertIn('id="spotify-embed"', html)
        self.assertNotIn('id="spotify-secret"', html)  # secret never in browser
        self.assertIn("spotify-logo", html)            # attribution

    # ---------------------------------------------------------- TLS / CA
    def test_bundled_certifi_roots_present_and_verified_context(self):
        bundle = Path(app.ca_bundle_path())
        self.assertTrue(bundle.exists())
        self.assertIn("vendor", bundle.parts)  # shipped, not system-dependent
        self.assertGreater(bundle.read_text().count("BEGIN CERTIFICATE"), 100)
        ctx = app.verified_ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_cert_verify_failure_retries_once_with_bundled_roots(self):
        # Simulate the Windows failure: system store cannot verify Spotify.
        err = urllib.error.URLError(ssl.SSLCertVerificationError(
            1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
               "unable to get local issuer certificate"))
        ok = io.BytesIO(b"{}")
        req = urllib.request.Request("https://accounts.spotify.com/api/token",
                                     data=b"grant_type=client_credentials")
        with mock.patch.object(app.urllib.request, "urlopen",
                               side_effect=[err, ok]) as uo:
            resp = app.urlopen_verified(req, timeout=5)
        self.assertIs(resp, ok)
        self.assertEqual(uo.call_count, 2)
        # First attempt: system default (no context). Retry: verified ctx.
        self.assertNotIn("context", uo.call_args_list[0].kwargs)
        ctx = uo.call_args_list[1].kwargs["context"]
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_non_cert_error_not_retried_and_no_unverified_anywhere(self):
        req = urllib.request.Request("https://api.spotify.com/v1/search")
        with mock.patch.object(app.urllib.request, "urlopen",
                               side_effect=urllib.error.URLError("dns fail")) as uo:
            with self.assertRaises(urllib.error.URLError):
                app.urlopen_verified(req, timeout=5)
        self.assertEqual(uo.call_count, 1)
        src = (Path(app.BASE) / "app.py").read_text()
        for banned in ("CERT_NONE", "_create_unverified_context",
                       "check_hostname = False", "verify=False"):
            self.assertNotIn(banned, src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
