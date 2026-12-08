# TASK: Port "DRONE 254" to a Python backend + TypeScript/React frontend — fully autonomous

You are working ALONE. The owner is away and will NOT answer questions. **Never stop to ask for
input, confirmation, or clarification.** When something is ambiguous, pick the option that best
preserves the current behaviour, write the decision down in `MIGRATION_REPORT.md`, and keep going.
Keep working until every item in the "Definition of Done" passes, or until you have exhausted
reasonable fixes. If you are truly blocked, record exactly why in the report and move on to the
next item. Do not sit idle.

Project root: `C:\Users\Administrator\Desktop\DRONE 254` (Windows 11, PowerShell available;
Python 3.14 and Node.js 26 are installed). The path contains a space — always quote it.

---

## 0. Hard safety rules (never break these)

1. **Back up first.** Before you change anything, copy the whole project folder to
   `C:\Users\Administrator\Desktop\DRONE 254_backup_before_migration` (skip it if it already exists).
   Never delete or modify the backup.
2. **Secrets.** `.env.txt` holds `ELEVENLABS_API_KEY` (and optionally `ELEVENLABS_VOICE_ID`,
   `ELEVENLABS_MODEL_ID`). `mpesa-prompt/config.json` holds the Safaricom Daraja credentials.
   - NEVER print, log, echo, copy into code or tests, or include their values in any file or report.
   - Do not rename, move, or rewrite these two files. The new backend must read them from the same
     locations (also accept `.env` as the existing code does).
   - The web server must never serve them (see §3.6).
3. **Do not spend ElevenLabs credits needlessly.** All automated tests must mock ElevenLabs. The only
   real ElevenLabs calls allowed are the server's normal start-up preload. Thanks to the cache rule in
   §3.3, that preload should find every file already cached and make **zero** calls.
4. **Never send a real M-Pesa STK push.** All `/api/stk` and `/api/check` tests must mock Daraja.
   Never call `/api/stk` against the live server with a real phone number.
5. **Do not delete `audio-cache/`** or any `.mp3` in it.
6. Leave `joystick/joystick.ino` and `Farm Drone Sim.html` (an old saved snapshot) untouched. Do not
   port the snapshot.
7. Version control: the folder is not a git repo. Run `git init` locally and create the `.gitignore`
   (§6) **before your first commit**. Commit after each phase passes its checks. **Never push** and
   never add a remote.

---

## 1. What exists today (read these files fully before you start)

| File | Role |
|---|---|
| `server.js` | Node HTTP server on **127.0.0.1:2540**. It serves `index.html`, proxies ElevenLabs TTS and sound effects (SFX) with a disk cache, mounts the M-Pesa routes, and serves `/pay`. |
| `mpesa-prompt/mpesa.js` | M-Pesa STK push logic (Daraja): OAuth token cache, password/timestamp, phone normalising, push and query. |
| `mpesa-prompt/server.js` | Standalone M-Pesa server on **127.0.0.1:2541** (serves `mpesa-prompt/index.html` at `/` plus the M-Pesa API). |
| `mpesa-prompt/index.html` | Small standalone M-Pesa payment page (vanilla JS). |
| `mpesa-prompt/config.json` | Daraja settings: environment, consumer_key, consumer_secret, passkey, shortcode, transaction_type, amount, account_reference, callback_url. |
| `index.html` | The whole game (about 290 lines of dense vanilla JS + Three.js r0.160 from unpkg): 3D farm, drone physics, modes, swarm, tractor comparison, Web Audio, Swahili voice, Web Serial joystick, M-Pesa panel. |
| `start.bat` / `mpesa-prompt/start.bat` | Windows launchers. |
| `audio-cache/` | Cached ElevenLabs mp3s (`sfx_<name>.mp3`, `tts_<hash>.mp3`). |
| `joystick/joystick.ino` | ESP32 firmware. It sends `x,y,btn` lines at 115200 baud. Do not change it. |

---

## 2. Target layout

```
DRONE 254/
  backend/
    app/
      __init__.py
      main.py            # FastAPI app for port 2540 (game + API + /pay)
      config.py          # .env.txt/.env loader, constants, paths
      elevenlabs.py      # TTS + SFX + cache + in-flight de-dupe + preload
      mpesa.py           # Daraja logic (port of mpesa.js)
      mpesa_server.py    # standalone app for port 2541
      security.py        # origin check / static-file guard
    tests/               # pytest: unit + API tests with mocked HTTP
    requirements.txt     # pinned versions
    pyproject.toml       # optional: ruff/mypy/pytest config
  frontend/
    package.json, tsconfig.json (strict), vite.config.ts, index.html
    src/
      main.tsx, App.tsx
      game/              # Three.js scene, drone, swarm, tractor, particles, physics, game loop (plain TS modules)
      audio/             # Web Audio synth, ElevenLabs SFX loader, voice queue
      voice/voiceLines.json   # ← the Swahili lines, moved out of index.html (single source of truth)
      input/             # keyboard + Web Serial joystick
      ui/                # React components: ControlPanel, StatusBar, LogPanel, ComparePanel, Subtitle, MpesaPanel
      api.ts             # typed fetch helpers
      types.ts
    tests/               # Vitest unit tests; Playwright e2e in frontend/e2e/
  mpesa-prompt/
    web/                 # small React+TS page replacing mpesa-prompt/index.html (separate Vite entry is fine)
    config.json          # unchanged, stays here
  audio-cache/           # unchanged
  .env.txt               # unchanged
  start.bat              # rewritten (§5)
  mpesa-prompt/start.bat # rewritten (§5)
  legacy/                # move the old server.js, mpesa-prompt/mpesa.js, mpesa-prompt/server.js,
                         #   index.html, mpesa-prompt/index.html here ONLY after the new version passes everything
  MIGRATION_REPORT.md
```

Stack: **Python 3.12+ with FastAPI, uvicorn, and httpx** (async), plus pytest, pytest-asyncio, and
respx (or httpx MockTransport) for mocking. Frontend: **Vite + React 18+ + TypeScript (strict)**, with
`three@0.160.x` and `@types/three` from npm (no unpkg import map) and `@types/w3c-web-serial`.
Use a virtual env at `backend/.venv`.

---

## 3. Backend spec — behaviour must match `server.js` + `mpesa.js` exactly

### 3.1 Config
- Read `.env.txt` then `.env` from the project root, line by line, with the regex
  `^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$`. Ignore empty values and strip one pair of surrounding quotes.
  Do NOT use python-dotenv's override semantics if they differ. Re-implement this parser exactly.
- `KEY = ELEVENLABS_API_KEY`
- `VOICE = ELEVENLABS_VOICE_ID or "JBFqnCBsd6RMkjVDRZzb"`
- `TTS_MODEL = ELEVENLABS_MODEL_ID or "eleven_v3"`
- If the key is missing, log a warning: voice will fall back to the browser.
- Create `audio-cache/` if it is missing.

### 3.2 Endpoints on 127.0.0.1:2540 (bind to 127.0.0.1 only, never 0.0.0.0)
| Route | Behaviour |
|---|---|
| `GET /api/status` | `{"eleven": <bool key present>}` |
| `GET /api/tts?text=` | 503 `no key` if no key. Trim the text; 400 `bad text` if it is empty or longer than 400 chars. Otherwise return mp3 bytes, `Content-Type: audio/mpeg`, `Cache-Control: max-age=86400`. |
| `GET /api/sfx?name=` | 503 if no key; 404 `unknown sfx` if the name is not in the SFX table; otherwise mp3 (same headers). |
| `GET /api/info` | `{"amount": number (default 1), "env": config.environment}` |
| `POST /api/stk` | Body `{"phone": "..."}`. Normalise with `to254`. On an invalid number, return 400 `{"ok": false, "error": "That doesn't look like a Safaricom number (e.g. 0712345678)"}`. On success, 200 `{"ok": true, "id": CheckoutRequestID, "phone": phone}`; on Daraja failure, 502 `{"ok": false, "error": ..., "phone": phone}`. Log the time, phone, and result. |
| `GET /api/check?id=` | `{"state": "waiting"}` or `{"state": "paid"|"failed", "desc": ResultDesc}`. Log a non-waiting result. |
| `GET /pay` | Serves the built standalone M-Pesa page. |
| `GET /` and static | Serves the built React game from `frontend/dist` (index.html + hashed assets). |
| Upstream errors | Any unhandled ElevenLabs or Daraja exception returns **502** with the error message as plain text, as today. |

### 3.3 ElevenLabs + cache (CRITICAL: must reuse the existing cache files)
- TTS cache filename: `"tts_" + sha1((VOICE + "|" + TTS_MODEL + "|" + text).encode("utf-8")).hexdigest()[:16] + ".mp3"`.
  This must be byte-for-byte compatible with the Node version. All 54 fixed voice lines are already
  cached under this scheme. If they don't match, the app will spend credits regenerating them.
- TTS call: `POST https://api.elevenlabs.io/v1/text-to-speech/{VOICE}?output_format=mp3_44100_128`,
  JSON `{"text": text, "model_id": TTS_MODEL}`, headers `xi-api-key`, `Content-Type: application/json`,
  `Accept: audio/mpeg`. A non-2xx response raises `ElevenLabs {status}: {first 300 chars of body}`.
- SFX table (copy exactly):
  - hum: "Agricultural quadcopter drone, four propellers hovering, steady smooth buzzing hum, close up, continuous", dur 6, loop
  - spray: "Pressurized crop sprayer nozzles hissing fine liquid mist, steady continuous spray", dur 4, loop
  - tractor: "Old diesel farm tractor engine idling and chugging, steady continuous rumble", dur 6, loop
  - ping: "Short friendly electronic scanner detection beep, clean UI notification", dur 0.6
  - chime: "Short pleasant success chime, two bright rising notes", dur 1.2
  - mode: "Short sci-fi interface switch blip, soft", dur 0.5
- SFX cache file: `sfx_<name>.mp3`. Call `POST /v1/sound-generation` with
  `{text, duration_seconds, prompt_influence: 0.5, loop: bool, model_id: "eleven_text_to_sound_v2"}`.
  On failure, log `sfx retry without loop:` and retry once with only `{text, duration_seconds, prompt_influence}`.
- Cache logic: if the file exists, return its bytes. Otherwise use an **in-flight de-dupe map**
  (a single `asyncio` task/future per filename) so concurrent requests for the same clip make only
  ONE upstream call. Write the file, then return it. Remove the map entry when done, whether it
  succeeded or failed.
- **Preload on start-up** (background task, never blocks serving): if a key is present, fetch every
  SFX, then every voice line from `frontend/src/voice/voiceLines.json` that does not contain `{`,
  one at a time. Already-cached clips make no network call. At the end, log
  `Voices ready: {done}/{total} clips cached` (+ ` ({failed} failed - will retry next start)`).
  This replaces the old trick of regex-parsing `index.html`.

### 3.4 M-Pesa (port of `mpesa.js`)
- Re-read `mpesa-prompt/config.json` on every request (as today).
- Host: `https://api.safaricom.co.ke` if `environment == "production"`, else `https://sandbox.safaricom.co.ke`.
- Token: `GET /oauth/v1/generate?grant_type=client_credentials` with Basic auth of
  `consumer_key:consumer_secret`. Cache the token until `now + (expires_in or 3599) - 60` seconds.
  If there is no `access_token`, raise `Daraja login failed (HTTP {status}) - check consumer key/secret`.
- Password: base64(shortcode + passkey + timestamp), where timestamp is `YYYYMMDDHHmmss` in **local time**.
- POST helper: Bearer token + JSON. If the response is not JSON, return
  `{"errorMessage": "HTTP {status}: {first 200 chars}"}`.
- `to254(phone)`: strip non-digits. A leading `0` becomes `254` + rest; a 9-digit number becomes
  `254` + number. Valid only if it matches `^254[17]\d{8}$`, else None.
- STK push body: BusinessShortCode, Password, Timestamp,
  `TransactionType = transaction_type or "CustomerPayBillOnline"`, `Amount = amount or 1`,
  PartyA = phone, PartyB = shortcode, PhoneNumber = phone,
  `CallBackURL = callback_url or "https://example.com/mpesa/callback"`,
  `AccountReference = str(account_reference or "Payment")[:12]`, `TransactionDesc = ...[:13]`.
  Success when `str(ResponseCode) == "0"`; otherwise error = `errorMessage or ResponseDescription or json.dumps(r)`.
- Check: `POST /mpesa/stkpushquery/v1/query`. Let `code = str(ResultCode ?? errorCode ?? "")`.
  The state is `waiting` if `ResultCode` is not a key, OR code is `4999` or `500.001.1001`, OR the
  JSON text matches /processing/i. Otherwise it is `paid` if code is `"0"`, else `failed`, with
  `desc = ResultDesc or ""`.
- Standalone server `mpesa_server.py` on **127.0.0.1:2541**: `/` serves the standalone page, plus
  `/api/info`, `/api/stk`, `/api/check`. Any other path returns 404. Unhandled errors return 500
  `{"ok": false, "error": msg}`.

### 3.5 Origin / CORS rules (same as today)
- If the `Origin` header is the literal `null` (page opened from `file://`), respond with
  `Access-Control-Allow-Origin: null`.
- For `/api/*`, if an Origin is present and it is not `http://127.0.0.1:2540` or
  `http://localhost:2540`, return **403 `forbidden`**. Also allow the Vite dev-server origins
  `http://127.0.0.1:5173` and `http://localhost:5173`, and note this in the report.

### 3.6 Static file guard
Serve only the built frontend. Never serve anything whose path contains a dotfile segment,
`.env`, `config`, `audio-cache`, `backend`, `.venv`, or `..`. Prevent path traversal by resolving
the path and confirming it is inside `frontend/dist`. Unknown paths return 404 `not found`.

---

## 4. Frontend spec — the game must look and behave the same

Convert `index.html` to Vite + React + strict TypeScript. **Architecture rule:** Three.js, physics,
particles, and audio live in plain TS classes/modules driven by a single `requestAnimationFrame` loop.
React renders only the overlay UI and receives throttled state (about 10 Hz is fine). Never put
per-frame data into React state.

Port all of these faithfully (keep the constants and numbers identical):

1. **Scene**: sky colour 0x87ceeb, fog 80–250, hemisphere + directional light, 600×600 grass,
   field F=60 soil, ridges every 3 units, merged-geometry corn plants every 2×3 units with the
   random 4% pest / 3% disease / rest ok split, and the 4 materials (ok/pest/disease/done).
2. **Drone model**: body, tank, camera, skids, 4 arms, motors, red/green nav lights, spinning props,
   scan beam cone (scales with altitude), hidden spray cone.
3. **Modes** MANUAL / AUTO / AUTOMATION / COMPARE. Use the same buttons, the `M` key cycling the first
   three, a lawn-mower waypoint pattern every 7 units at altitude 8, and the scan radius = altitude × 0.5.
   AUTOMATION/COMPARE claim the nearest found untreated plant, hover at y=3, and spray for 0.8 s.
   Log `SCAN DONE: x pest, y disease`.
4. **Manual flight**: WASD, Q/E altitude, arrow-key yaw with easing, speed 30 horizontal / 12
   vertical, velocity easing `ease(4,dt)`, tilt from velocity (0.012), altitude clamp 1–30, hover bob,
   SPACE or the joystick button sprays with `treat(1.8)`. Ignore keys while an `<input>` has focus.
5. **Swarm**: drone count input 1–50. Extra drones are clones that split the rows (`i % n`). When the
   swarm is active in a non-manual mode, switch to the overview camera (0,95,100) and enlarge the
   particle size.
6. **COMPARE mode**: second field at x offset 150, tractor model, tractor waypoints, squashed-crop
   detection by wheel position, CO₂ at 0.011 kg/s, 1500-particle exhaust smoke, chase camera C2,
   **split-screen scissor rendering**, and the bottom comparison panel with the same text and colours.
7. **Spray particles**: 15000 points, 4 nozzles × 14 per frame, gravity 9.8, drag 0.97.
8. **HUD**: status line (mode, altitude, detected/treated/total infected), log panel (newest first,
   max height 150), key help text, subtitle box `#sub` with fade.
9. **Web Serial joystick**: the "Connect Joystick (USB)" button runs requestPort at 115200 baud and
   parses `x,y,btn` or `x,y,z,btn` lines (0–1023, deadzone 0.1, btn 0 = pressed). On error, log
   `Serial error: ... (use Chrome/Edge)`. Feature-detect `navigator.serial`.
10. **Audio** (starts on the first pointerdown/keydown): the synth drone buzz (3 sawtooth oscillators +
    lowpass), noise spray layer, LFO tractor layer, master gain 0.5, voice gain 1.4, engine ducking
    while talking, and the Sound ON/OFF button. Load ElevenLabs SFX via `/api/sfx`; the looped ones
    replace their synth layers. One-shots (ping/chime/mode) have a synth fallback and a 0.25 s
    rate limit.
11. **Voice**: move the entire `SW` object into `src/voice/voiceLines.json` **with every string
    character-for-character identical** (including `[excited]`/`[laughs]` tags, punctuation, and
    Swahili spelling). Port `say()` (cooldowns, priority queue max 3, no immediate repeat,
    `{var}` substitution), `swNum()` Swahili numbers, the stale-line drop (25 s for p≥3, else 9 s),
    the ElevenLabs buffer cache, browser `speechSynthesis` fallback (sw-KE), subtitles with tags
    stripped, the voice ON/OFF button, and the triggers: found/many/treated/allDone/high/low/fast/
    hover/idle/tractor/tractorDone/joy/joyErr/swarm/solo/mode_*/greet/mp*.
12. **M-Pesa panel** in the game: phone input, Enter key or button sends; poll `/api/check` every 5 s
    up to 36 times; identical messages; voice lines mpSent/mpPaid/mpFail; "Server not running - open
    with start.bat" when the fetch fails.
13. **API base**: `''` normally. Use `http://127.0.0.1:2540` when `location.protocol === 'file:'`.
    In `vite.config.ts`, proxy `/api` and `/pay` to `http://127.0.0.1:2540` for dev.
14. The standalone M-Pesa page becomes a tiny React+TS app with the same look (green card) and
    behaviour, built to a separate entry served at `/pay` (2540) and `/` (2541).

Strict TS: `"strict": true`, `"noUncheckedIndexedAccess": true`. **No `any`** except a commented
unavoidable case. No `@ts-ignore`.

---

## 5. Launchers (Windows)

Rewrite `start.bat` so that a double-click works on a fresh machine:
1. Check that `python` and `node` exist; if one is missing, print a download link and pause.
2. If the server is already running (`curl -s http://127.0.0.1:2540/api/status`), open the browser and exit.
3. Create `backend\.venv` if it is missing, and `pip install -r backend\requirements.txt` if it is
   missing or the requirements changed (use a stamp file).
4. If `frontend\dist\index.html` is missing or older than the sources, run `npm ci` (or `npm install`
   when there is no lock file) and `npm run build` in `frontend`.
5. Open http://127.0.0.1:2540 after about 2 s, then run
   `backend\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 2540` from `backend`.
   Keep the window open.

Rewrite `mpesa-prompt\start.bat` the same way for port 2541 (`app.mpesa_server:app`).

---

## 6. `.gitignore` (create BEFORE the first commit)
```
.env
.env.txt
mpesa-prompt/config.json
audio-cache/
backend/.venv/
**/__pycache__/
frontend/node_modules/
frontend/dist/
**/node_modules/
*.log
.pytest_cache/
test-results/
playwright-report/
```
Before every commit, run `git status` and `git diff --cached --name-only`. Confirm that neither
`.env.txt` nor `config.json` is staged. If one is, unstage it and fix `.gitignore`.

---

## 7. Work in phases. Run the FULL check loop after EVERY phase. Do not advance until it is green.

**Phase A**: backup, git init, .gitignore, read all files, and write a short plan in `MIGRATION_REPORT.md`.
**Phase B**: backend config + M-Pesa module + tests.
**Phase C**: backend ElevenLabs/cache/preload + static/origin guard + tests.
**Phase D**: frontend scaffold, voiceLines.json, typed API, UI shell (builds, renders an empty scene).
**Phase E**: port scene, drone, modes, physics, particles.
**Phase F**: swarm + COMPARE (tractor, smoke, split screen).
**Phase G**: audio, voice, joystick, M-Pesa panel, standalone M-Pesa page.
**Phase H**: launchers, end-to-end tests, move legacy files to `legacy/`, final report.

### The check loop (run all of it; fix every failure; re-run until clean; then commit)
Backend (from `backend/`, using the venv):
- `python -m pytest -q` — all pass.
- `python -m ruff check .` and `python -m mypy app` (if configured) — no errors.

Frontend (from `frontend/`):
- `npx tsc --noEmit` — 0 errors.
- `npx eslint .` (if configured) — 0 errors.
- `npx vitest run` — all pass.
- `npm run build` — succeeds.

Live smoke test (Phase C onward). Start uvicorn in the background on 2540, then:
- `GET /api/status` returns 200 JSON with the `eleven` bool.
- `GET /api/info` returns 200 with `amount` and `env`.
- `GET /api/sfx?name=hum` returns 200 `audio/mpeg` with the same byte length as `audio-cache/sfx_hum.mp3`
  (served from the cache, no API call).
- `GET /api/sfx?name=nope` returns 404. `GET /api/tts?text=` returns 400. A 401-char text returns 400.
- `GET /api/tts?text=Tayari! Mmea umetibiwa.` (URL-encoded) returns 200. **Record the number of files
  in `audio-cache/` before and after; it must not change** (this proves cache compatibility).
- `GET /.env.txt`, `/mpesa-prompt/config.json`, `/audio-cache/sfx_hum.mp3`, `/../server.js`,
  `/%2e%2e/server.js`, and `/backend/app/main.py` all return 404.
- `/api/status` with header `Origin: http://evil.example` returns 403; with `Origin: null` it returns
  200 and `Access-Control-Allow-Origin: null`.
- `POST /api/stk` with `{"phone":"123"}` returns 400 with the exact error text (no Daraja call is made).
- Stop the server afterwards. Always kill the background processes you start. Check that ports
  2540/2541 are free before starting.

Browser end-to-end (Phase E onward): Playwright + Chromium against the live server. Launch Chromium
with `--use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader` so WebGL works headless.
Tests:
- The page loads with **zero console errors** and zero failed requests (except the expected
  ElevenLabs-less paths).
- A `<canvas>` exists with non-zero size; a screenshot is not blank (the pixel variance is above a threshold).
- The status text shows `Mode: MANUAL`. Clicking each mode button updates it; pressing `m` cycles.
- Holding `e` for 1 s increases the altitude shown in the HUD.
- AUTO mode: after some seconds, the "Detected" count is > 0 (speed things up with Playwright's
  clock or a test-only query flag like `?fast=1` if needed).
- COMPARE mode: the comparison panel is visible and contains `TRACTOR` and `DRONE`.
- Setting the drone count to 5 logs `5 drone(s) active`.
- The M-Pesa panel shows `KSh` text from `/api/info`.
- `/pay` renders the green M-PESA card.

Also add unit tests for: the `.env` parser, `to254` (0712345678 → 254712345678, 712345678 →
254712345678, +254 112 345 678 → 254112345678, 0812345678 → None, "" → None), the password/timestamp
format, check-state mapping (every branch), the TTS hash for a known line, in-flight de-dupe (two
concurrent requests make one upstream call), the SFX retry-without-loop path, the token cache
(second call makes no OAuth request), `swNum` (0, 7, 10, 15, 40, 99, 100, 123), and the `say()`
queue/cooldown logic.

**Cache-compatibility test (mandatory):** a pytest that loads `frontend/src/voice/voiceLines.json`,
takes every string without `{`, computes the cache filename with the default VOICE/MODEL, and asserts
that **all 54** exist in `audio-cache/`. If this fails, the JSON text or the hashing is wrong. Fix it
before doing anything else.

If a check fails: read the error, fix the root cause (do not delete or skip the test, and do not
weaken assertions to make it pass), and re-run the whole loop. If the same failure persists after 5
genuine attempts, record it in the report with the error output, then continue with what you can.

---

## 8. Definition of Done
- [ ] Every check in §7 passes in one final clean run, starting from a fresh `npm run build` and server start.
- [ ] Double-clicking `start.bat` (simulate by running it) starts the server, and the game is reachable at http://127.0.0.1:2540.
- [ ] Feature parity with the old `index.html` for every item in §4 (tick each one in the report).
- [ ] No new files were created in `audio-cache/` during testing; no real STK push was sent.
- [ ] No secret values appear in any tracked file, log, or report (grep the repo for the first 8 chars of the key, reading them from `.env.txt` into memory only, and confirm 0 hits outside `.env.txt`).
- [ ] Old JS/HTML moved to `legacy/` (not deleted); the backup folder exists.
- [ ] `MIGRATION_REPORT.md` contains: what was done; how to run (prod + dev); test commands and their final output summary; every decision taken without the owner; known limitations (e.g. Web Serial is Chrome/Edge only); and anything left unfinished with the reason.
- [ ] A final git commit exists. Nothing was pushed.

Begin now with Phase A. Do not ask any questions.
