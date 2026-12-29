# TuneX — Music Player

A personal, legal music player for six language families —
**Punjabi/Saraiki · Urdu/Hindi · Pashto · Turkish · Arabic · English** —
built with **Python standard library + SQLite**, plus Mozilla root
certificates bundled via certifi (`vendor/certifi/`, MPL-2.0) so HTTPS
verification also works on Windows PCs whose Python CA store is incomplete.
No pip installs, no
account, no card. Dark OLED design, green accent, light theme optional.

## Run it

- **Windows:** double-click `RUN-TuneX.bat` (first run makes a Desktop
  shortcut; later launches skip setup). Browser opens
  `http://127.0.0.1:8765`.
- **Any OS:** `python3 app.py` (Python 3.9+). Set `PORT=9000` to change port,
  `TUNEX_DATA=/path` to move the database/downloads folder.

## Legal sources — what plays, what downloads

| Source | Plays | Downloads |
|---|---|---|
| **Spotify** (free developer app) | Catalogue search in unified results; Embed playback, or Web Playback SDK with your own Premium authorization | **Never — no download button** |
| **Jamendo** (free `client_id`) | Full tracks | **Only** when `audiodownload_allowed=true` |
| **Audius** (no key) | Full tracks | **Only** when `is_downloadable=true` |
| **iTunes** (no key) | 30-second previews, clearly badged | Never — no download button |
| **Radio Browser** | Live Pakistan + language stations | Never — live stream |
| **Podcasts** (iTunes directory + publisher RSS) | Full episodes from the publisher's feed | Streaming only here |
| **LRCLIB** | Synced/plain lyrics, tap a line to seek | — |
| **Your files** | MP3/M4A/OGG/WAV/FLAC upload or drag-drop | Already yours |

Download rights are **re-verified server-side** against Jamendo/Audius before
any byte is fetched, so a forged request cannot pull restricted audio.
Every download saves the audio **plus a `.licence.txt` attribution note**
(source, licence, SHA-256) in `data/downloads/`.

## Spotify search + live playback

Create a free app at https://developer.spotify.com/dashboard and add the
Redirect URI shown in **Settings → Spotify** (default
`http://127.0.0.1:8765/api/spotify/callback`). Paste Client ID in Settings and put `SPOTIFY_CLIENT_SECRET` only in `.env`
(copy `.env.example`, restart after editing; never paste the secret in the browser/chat).
Client Credentials powers catalogue metadata/search inside the same unified
search as Jamendo/Audius/iTunes. Playback never uses a captured stream URL:
it opens Spotify's Embed player, or — after **Connect Spotify Premium**
(Authorization Code + PKCE, `streaming` scope) — the Web Playback SDK.
Without Premium/authorization the Embed fallback is used. Spotify tracks
show **no download button**, and the server rejects forged Spotify
download requests with 403.

## Spotify Personal-tier rules (applied in v1.2.0)

- **Tier:** TuneX assumes **Personal** if unknown. Confirm at
  https://developer.spotify.com/dashboard (select the app; Client ID alone does not
  identify tier). Spec: https://developer.spotify.com/reference/web-api/open-api-schema-personal.yaml
  — TuneX calls only `GET /search` (limit ≤10, q ≤250), `GET /me`,
  `PUT /me/player/play`, all present in that spec.
- **Personal, non-commercial only:** app owner + up to **5 users** added in
  Dashboard → User Management; anyone else gets 403 even after sign-in.
  Commercial/wider use: https://developer.spotify.com/business/apply
- **Owner Premium required** for every request; signed-in users need Premium only
  to control playback. 403 messages in-app name these likely causes.
- **Auth:** Client Credentials for public catalogue search only; Authorization
  Code + PKCE for user data/playback. Minimal scopes: `streaming`,
  `user-read-email`, `user-read-private` (Web Playback SDK) +
  `user-modify-playback-state` (play endpoint). Redirect URI is loopback
  `http://127.0.0.1:8765/api/spotify/callback` — never localhost/wildcards.
- **Secret/tokens:** secret only in `.env`/environment, never client-side, DB,
  Settings form or export. Tokens stay in the local DB (permissions tightened
  where the OS allows), refresh automatically, and refresh failure clears them
  and asks for re-authorization.
- **429:** `QUOTA_EXCEEDED` stops that endpoint with no automatic retry;
  otherwise `Retry-After` is honoured (short waits only). Spotify search is
  cached **in memory for 5 minutes** to save quota and is never persisted;
  Spotify content is stored only as strictly necessary for your own
  liked/playlists/history, never used to train/feed ML/AI models.
- **Attribution:** Spotify content is labelled with the Spotify name/logo mark
  in the sidebar, track badges, Settings and Embed player.

## Jamendo client_id

Free for personal use at https://devportal.jamendo.com. Paste it in
**Settings** (stored only in the local SQLite DB, masked in the UI, never in
exports), or copy `.env.example` to `.env` and fill `JAMENDO_CLIENT_ID`.
Jamendo needs no client secret. Without a key, Jamendo is off and
everything else keeps working — the app says so plainly instead of failing.

## Features

- **Home:** continue listening, Audius trending, one rail per language with
  tappable search-term chips (e.g. `saraiki folk`, `pashto attan`,
  `urdu ghazal`, `turkish sufi`, `arabic nasheed`, `lofi beats`), Play-rail.
- **Search:** Spotify + Jamendo + Audius + iTunes together, source filter chips, downloadable-only
  toggle, recent searches, per-source error messages with retry (one source
  down never blocks the others).
- **Player:** queue, shuffle, repeat off/all/one, seek, volume, mute,
  speed 0.5–2×, sleep timer, keyboard (Space, N/P, arrows, L, Q, /),
  queue + position survive restart.
- **Playlists:** create/rename/duplicate/delete, add/remove/reorder,
  duplicate-name and duplicate-track protection, Play/Shuffle, M3U export,
  save-queue-as-playlist.
- **Library:** liked, local files, history; **Downloads** page with storage
  total, licence viewer, offline playback; **Stats:** minutes, plays,
  last-7-days chart, top tracks/artists.
- **Radio:** Pakistan stations first, language filters (Urdu, Punjabi,
  Pashto, Sindhi, English, Arabic, Turkish, Hindi), station search,
  favourites, LIVE badge, seek disabled with reason.
- **Podcasts:** search + language chips, real RSS episode lists.
- **Lyrics:** LRCLIB synced lines highlight as the song plays; duration
  guard so another song's words are never shown; honest no-lyrics state.
- **Settings:** Jamendo key + test button, theme, data saver (fewer results
  on slow connections), private session (history off), library export
  (JSON, no keys), clear history.

No dead buttons: every control works. Download is shown only where licensed;
Spotify/preview/radio tracks have no download button at all.

## Data & privacy

Everything lives in `data/` beside the app: `tunex.db` (playlists, likes,
history, settings, cache), `data/downloads/`, `data/local/`. Back up or move
that folder and your library moves with it. The server binds to
`127.0.0.1` only — nobody on your network can reach it.

## Tests

```
python -m unittest discover -s tests -v
```

Attack tests included: non-allowed Jamendo/Audius downloads blocked,
preview/radio/forged downloads blocked, XSS (frontend renders data with
`textContent` only), path traversal, duplicate playlist/track, queue/like/
history/stats, upload type-sniffing, API key never exported.

## Honest limits

- Spotify catalogue search needs your free developer app keys; Premium SDK
  playback needs your own Premium authorization and a supported browser.
  Embed may give previews if Spotify/browser encrypted-media rules require.
  Jamendo/Audius remain the licensed-download lanes. TuneX never rips or
  extracts restricted audio.
- Radio station streams are run by third parties; a dead station shows a
  stream error and you pick another.
- Personal, non-commercial use. Respect each track's licence note.

## TLS certificate fix (v1.2.1)
If Spotify showed `SSL: CERTIFICATE_VERIFY_FAILED ... unable to get local
issuer certificate`, that was the PC's Python CA store, not your keys.
TuneX now tries the system roots first and, only on a certificate-
verification failure, retries once with the bundled certifi Mozilla roots
(`vendor/certifi/cacert.pem`). Verification is never disabled. If it still
fails, check the PC date/time and antivirus HTTPS scanning.
