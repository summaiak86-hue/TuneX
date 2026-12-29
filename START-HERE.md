# TuneX v1.2.2 — Start Here (PC verify, exact steps)

## 1. Run on your PC (Windows)
1. Unzip `TuneX-Music-Player-v1.2.2-FINAL.zip` anywhere (e.g. Desktop).
2. Open the `TuneX` folder. Double-click **`RUN-TuneX.bat`**.
   - First run only: creates a **TuneX** Desktop shortcut, then starts.
   - Later runs: use the shortcut or the same .bat; setup is skipped.
3. Browser opens **http://127.0.0.1:8765** — that is TuneX on your PC.
4. Keep the black window open while listening. Close it (or Ctrl+C) to stop.
5. **No Python?** Install free from https://www.python.org/downloads/ and
   tick **"Add python.exe to PATH"**, then double-click the .bat again.
   Nothing else to install: no pip. Mozilla CA roots are bundled
   (`vendor/certifi/`) for Windows PCs with an incomplete Python CA store.

## 2. Verify in 2 minutes (no keys needed)
1. Home: press Play on any language rail (Punjabi/Saraiki, Urdu/Hindi,
   Pashto, Turkish, Arabic, English) — Audius full songs play with no key.
2. Search `Athra Ishq` — Audius full track + iTunes 30-second preview appear.
   Search also works in Roman Urdu, e.g. `dil diyan gallan`.
3. Download button appears **only** on tracks with the green
   **"Download allowed"** badge (licensed Jamendo/Audius). Spotify/iTunes/
   radio/podcast tracks never show a download button.
4. Downloads land in `data/downloads` with a licence note and play offline
   from the Downloads page.

## 3. Jamendo key (optional, free)
1. Your app: https://devportal.jamendo.com/admin/applications/1409628000963
   (or create one at https://devportal.jamendo.com).
2. Copy the **Client ID** (not the secret — TuneX never needs the secret).
3. In TuneX: **Settings → Jamendo client_id → paste → Save key → Test key**.
   Expected: "Jamendo key works".
   Alternative: copy `.env.example` to `.env`, set `JAMENDO_CLIENT_ID=...`,
   restart TuneX.

## 4. Spotify (optional, Personal app)
1. Create/open your free app at https://developer.spotify.com/dashboard.
   Confirm the Web API tier there (Personal assumed; a Client ID alone
   does not identify the tier). Personal = personal, non-commercial;
   owner + up to 5 users added under **User Management** only — anyone
   else gets 403. **App owner must have Spotify Premium**, or every
   request returns 403. Signed-in users need Premium only for playback.
2. App **Settings → Redirect URIs**: add exactly
   `http://127.0.0.1:8765/api/spotify/callback`
   (loopback IP with port; never `localhost`, never wildcards).
3. Copy `.env.example` to **`.env`** beside `app.py` and fill:
   `SPOTIFY_CLIENT_ID=...` and `SPOTIFY_CLIENT_SECRET=...`
   (placeholders only are shipped — no real secret is in this ZIP.
   Never paste the secret in chat or in the browser Settings form.)
4. Restart TuneX, then **Settings → Spotify → Test search**.
   Expected: Spotify results join Jamendo/Audius/iTunes in one search.
5. Playback: Spotify Embed player by default; **Connect Spotify Premium**
   in Settings enables in-app Web Playback SDK. **Spotify has no download
   button, ever.**

## 5. Audius
No key needed. Search, trending, full play work out of the box; download
only where the artist enabled it (`is_downloadable`).

## Troubleshooting
- **Port busy / page not opening:** close old TuneX black windows, run again.
- **Spotify 403:** owner not Premium, user not on allowlist, or missing scope.
- **Spotify 429:** quota/rate limit — wait; TuneX caches and stops retrying
  on quota exhaustion by design.
- **Spotify `CERTIFICATE_VERIFY_FAILED`:** fixed in v1.2.1 by bundled
  certifi roots (verified fallback, never unverified). If it persists,
  check PC date/time and antivirus HTTPS scanning — not your keys.
- **Jamendo empty:** key not saved or wrong Client ID — use Test key.
- Full guide: `README.md`. Tests: `python -m unittest discover -s tests`
  (33 tests, all should pass).
