# DRONE 254 — Migration Report

Project: `C:\Users\Administrator\Desktop\DRONE 254`
Target: Python 3.12+ (FastAPI/uvicorn/httpx) backend + Vite/React 18/TypeScript frontend, replacing the
Node `server.js` and vanilla-JS `index.html`.

Backup: `C:\Users\Administrator\Desktop\DRONE 254_backup_before_migration` (created in Phase A, untouched).
Legacy files are moved to `legacy/` only after the new stack passes every check.

## Plan

- Phase A — backup, git init, `.gitignore`, read sources, extract `frontend/src/voice/voiceLines.json`,
  write this report. (done)
- Phase B — backend `config.py` + `mpesa.py` + unit tests (env parser, `to254`, Daraja password/timestamp,
  check-state mapping, token cache). Config re-read every request; no secrets in code.
- Phase C — `elevenlabs.py` (exact TTS/SFX cache hashing, in-flight de-dupe, retry-without-loop, startup
  preload from `voiceLines.json`), `security.py` (origin + static guard), `main.py` (port 2540),
  `mpesa_server.py` (port 2541), cache-compatibility test (all 54 lines cached), live smoke tests.
- Phase D — Vite + React + strict TS scaffold, `voiceLines.json`, typed `api.ts`, UI shell, empty scene.
- Phase E — port scene, drone, modes/physics, spray particles, HUD/subtitle/log.
- Phase F — swarm clones, COMPARE tractor + exhaust smoke + split screen + comparison panel.
- Phase G — Web Audio synth/SFX, voice queue + `swNum` + `say`, Web Serial joystick, M-Pesa panel,
  standalone M-Pesa page (`/pay` and 2541 `/`).
- Phase H — `start.bat` launchers, Playwright e2e, move legacy files to `legacy/`, final report, commit.

## Decisions taken without the owner

- `.env.txt` is read first and `.env` overrides it; empty values are skipped (matches the Node parser
  exactly). The parser is re-implemented in `backend/app/config.py` rather than using python-dotenv.
- Startup preload is disabled with `DRONE254_PRELOAD=0` for tests/CI; it is on by default and, with the
  existing cache, logs `Voices ready: 60/60 clips cached` with zero upstream calls.
- Vite dev origins (`http://127.0.0.1:5173`, `http://localhost:5173`) are allowed for `/api/*` in addition
  to the two production origins, as the spec asks to note.
- The static guard rejects any dot-prefixed path segment and any path containing `config`, `backend`,
  `.venv` or `audio-cache` (substring check, like the old regex), then resolves inside `frontend/dist`.
  Unknown paths return 404 `not found`.
- `mpesa.stk_push()` expects an already-normalised 254 number; normalisation happens in the HTTP layer
  (`stk_endpoint`), matching the original `handle()`/`stkPush()` split.
- The Daraja token cache is process-wide (like the original module-level cache) and expires
  `expires_in - 60` seconds early.
- `frontend/dist/pay.html` is the standalone M-Pesa page; it is served at `/pay` (2540) and `/` (2541).
  Both return 404 for that file until the frontend build exists.
- `audio-cache/` contains 59 TTS files; the 54 non-template lines in `voiceLines.json` all match the
  Node hash (5 extra clips are unused leftovers and were not touched).

## Check log

### Phase A — complete
- Backup created at `C:\Users\Administrator\Desktop\DRONE 254_backup_before_migration`.
- `git init`, `.gitignore` created before the first commit; first commit `68ddb7a`.
- `frontend/src/voice/voiceLines.json` extracted from `index.html` (26 keys, 56 strings, 54 without
  placeholders); all 54 resolve to existing `audio-cache/tts_*.mp3` files using the default
  `JBFqnCBsd6RMkjVDRZzb` / `eleven_v3` hash.

### Phase B — complete
- `backend/app/config.py`, `backend/app/mpesa.py`, `backend/tests/test_config.py`,
  `backend/tests/test_mpesa.py`, `backend/requirements.txt`, `backend/pyproject.toml`.
- `python -m pytest -q`: 63 passed (after Phase C tests were added; the M-Pesa/config suites are green).
- `python -m ruff check .`: all checks passed.
- `python -m mypy app`: no issues.

### Phase C — complete
- `backend/app/elevenlabs.py`, `security.py`, `main.py`, `mpesa_server.py`, and tests
  `test_elevenlabs.py`, `test_voice_cache.py`, `test_api.py`.
- Cache-compatibility test passes: all 54 fixed lines exist under the Node-compatible hash.
- Live smoke on 127.0.0.1:2540: **18/18 checks passed**, including cached SFX/TTS byte equality,
  `audio-cache` count unchanged (65 files before and after), all secret/config/audio/backend paths 404,
  origin 403/`null` behaviour, exact `/api/stk` 400 text, and `/pay` 404 before the frontend build.
- Startup preload logs `Voices ready: 60/60 clips cached` with no failures (all cache hits, zero API calls).
- A stale legacy `node.exe` was occupying 2540 and was stopped before the live test; the new uvicorn owns
  the port during tests.
## Phase D — complete
- Scaffold: Vite + React 18 + strict TS (`noUncheckedIndexedAccess`), `frontend/index.html`, `pay.html`,
  `vite.config.ts` (two entries, `/api` + `/pay` proxies to 2540), `vitest.config.ts`, `tsconfig.json`.
- `src/voice/voiceLines.json` (26 keys, 56 strings, 54 fixed), typed `api.ts`, `types.ts`, UI shell, empty
  scene. `npm run build` succeeds, `tsc --noEmit` clean.
- Unit tests: `src/voice/swNum.test.ts` (0/7/10/15/40/99/100/123) and
  `src/voice/VoiceEngine.test.ts` (cooldown, no immediate repeat, queue cap + priority, `{var}`
  substitution) — 5/5 pass.

## Phase E — complete
- `src/game/field.ts` (1700 plants per field, 4 materials + done/squashed, scan/treat/findUntreated),
  `drone.ts` (rig, props, beam, spray cone), `physics.ts`, `particles.ts` (15000 spray droplets, smoke),
  `Game.ts` (rAF loop, modes, manual flight, swarm, 10 Hz HUD). Build clean.

## Phase F — complete
- `tractor.ts` (second field at +150, waypoints, squashed-crop detection by wheel position, CO2
  0.011 kg/s, 1500-particle exhaust smoke, chase camera C2), split-screen scissor rendering, and
  `ComparePanel` text/colours. The Playwright COMPARE test passes.

## Phase G — complete
- `AudioEngine` (synth hum/spray/tractor layers, `/api/sfx`, one-shot fallbacks + 0.25 s rate limit,
  engine ducking, voice gain 1.4, master 0.5, `stopVoice`), `VoiceEngine` (queue max 3, priorities,
  cooldowns, stale drop, `swNum`, ElevenLabs buffer cache, speechSynthesis fallback, subtitles with
  tags stripped), `InputState`/`joystick` (Web Serial 115200, `x,y,btn` / `x,y,z,btn`, deadzone 0.1,
  btn 0 pressed), `MpesaPanel` (poll 5 s x 36, exact messages, "Server not running - open with
  start.bat"), and the `PayPage` (green card, same flow) built to `dist/pay.html` and served at `/pay`
  (2540) and `/` (2541). The 2541 server also serves `/assets/*` so the page's hashed JS/CSS load.
- Playwright: 7/7 (clean load + non-blank canvas, mode buttons/M/COMPARE panel, E climb, AUTO detects
  with `?fast=1`, drone-count log, M-Pesa "KSh", `/pay` green card).

## Phase H — complete
- `start.bat` (root): checks python/node, opens the game if 2540 is already up, creates the venv,
  bootstraps pip with `ensurepip` when missing, installs `requirements.txt` when the MD5 stamp changes,
  rebuilds the frontend when `frontend/src`/config is newer than `dist`, then runs uvicorn from
  `backend` on 2540 and opens the browser after 2 s.
- `mpesa-prompt/start.bat`: the same for 2541 (`app.mpesa_server:app`), opening the M-Pesa page.
- Both launchers were executed: 2540 returned `{"eleven":true}`, `/pay` 200 and the browser loaded the
  game assets; 2541 returned `/api/info` `{"amount":1,"env":"sandbox"}`, `/` 200, `/assets/*` 200, the
  invalid-phone `/api/stk` 400 with the exact text, and a Playwright render of `/` with no console
  errors.
- Legacy moved to `legacy/` after the new stack passed; the backup is untouched; `audio-cache` stayed
  at 65.

Legacy mapping (old files preserved, not deleted):

| Old path | `legacy/` |
|---|---|
| `index.html` | `legacy/index.html` |
| `server.js` | `legacy/server.js` |
| `mpesa-prompt/mpesa.js` | `legacy/mpesa.js` |
| `mpesa-prompt/server.js` | `legacy/mpesa-server.js` |
| `mpesa-prompt/index.html` | `legacy/pay.html` |
| root `start.bat` (old) | `legacy/start.bat` |
| `mpesa-prompt/start.bat` (old) | `legacy/mpesa-start.bat` |

`mpesa-prompt/config.json` stays in place (secret, gitignored). `joystick/joystick.ino` and
`Farm Drone Sim.html` were not touched.

## Final check loop (one clean run, fresh build)
- Backend (`backend/`): `python -m pytest -q` -> **63 passed**; `python -m ruff check .` ->
  **All checks passed!**; `python -m mypy app` -> **no issues found in 7 source files**.
- Frontend (`frontend/`): `npx tsc --noEmit` -> **0 errors**; `npx vitest run` -> **5 passed
  (2 files)**; `npm run build` -> **built** (only the existing 505 kB Three.js chunk-size warning).
- Live smoke (`smoke2540.py`, starts its own uvicorn on 2540): **19/19** — cached SFX/TTS byte
  equality, `audio-cache` unchanged (65 -> 65), secret/audio/backend/traversal paths 404, origin
  403/`null`, exact `/api/stk` 400 text, `/pay` 200, `/` 200.
- Playwright (Chromium + swiftshader against the live server): **7 passed** (19.7 s).
- Audio cache: **65 files before and after** the full smoke + e2e (no new clips, no ElevenLabs spend).
- No real STK push: every `/api/stk` call in the tests/e2e used the invalid phone `123` and returned
  400 before Daraja; the e2e never submits the pay form.
- Secret scan: the first 8 characters of `ELEVENLABS_API_KEY` (read from `.env.txt` into memory only)
  have **0 hits outside `.env.txt`**; the first 8 characters of the Daraja consumer key/secret/passkey
  have **0 hits outside `mpesa-prompt/config.json`**.
- Git: final commit after this report; no remote configured, nothing pushed.

## Decisions added in D-H
- Test-only `?fast=1` query flag raises the frame-delta cap from 0.05 to 0.5 s so headless SwiftShader
  (low FPS) can traverse a field row in real time for the AUTO e2e. Normal play is unaffected;
  documented in `Game.ts`.
- 2541 serves `/assets/*` from `frontend/dist/assets` so the built standalone page's hashed JS/CSS
  load. This is a deliberate exception to "any other path 404" and is confined to the assets directory
  with a resolved-path containment check.
- The launchers bootstrap pip with `python -m ensurepip` when the venv has none (the venv was created
  with `uv venv`, which omits pip) and install when an MD5 stamp of `requirements.txt` changes.
- The standalone M-Pesa page is a second Vite entry (`frontend/pay.html` -> `frontend/dist/pay.html`)
  rather than a separate `mpesa-prompt/web` project. Section 2 suggested `mpesa-prompt/web`, but
  section 4.14 requires the same build at `/pay` on 2540 and `/` on 2541, and one shared `dist`
  guarantees both are identical.
- No ESLint config exists in the repo, so `npx eslint .` was skipped ("if configured"); `tsc --noEmit`
  covers type-checking.
- `pngjs` was added as a dev-only dependency for the Playwright screenshot-variance check.
- Re-entering COMPARE restarts the tractor route if it had finished, so the comparison is reproducible.

## Known limitations
- Web Serial works in Chrome/Edge only (feature-detected; the button logs the serial error elsewhere).
- Headless software WebGL is slow; the e2e uses `?fast=1` for AUTO. On real hardware the game runs at
  the original speed.
- The 2541 server serves the page, its assets and the three API routes; every other path is 404 and
  unhandled errors return the JSON 500 (per section 3.4).
- The M-Pesa panel polls for up to 3 minutes (36 x 5 s), exactly as the original.
- No real Daraja/ElevenLabs calls were made during testing (mocked/cached).
- The old Node server and vanilla game are preserved in `legacy/` and the backup folder, not deleted.

## Definition of Done
- [x] Every section 7 check passes in one final clean run (fresh `npm run build`, server start, 19/19
      smoke, 7/7 Playwright, 63 pytest, ruff/mypy/tsc/vitest clean).
- [x] `start.bat` (double-click equivalent) starts the server and the game is reachable at
      http://127.0.0.1:2540 (tested by running it: `{"eleven":true}`, `/pay` 200, browser loaded assets).
- [x] Feature parity with the old `index.html` for every section 4 item (ticks below).
- [x] No new files in `audio-cache/` (65 before/after); no real STK push.
- [x] No secret values in any tracked file/log/report (scan above).
- [x] Old JS/HTML in `legacy/` (not deleted); backup exists at `..._backup_before_migration`.
- [x] This report contains what was done, how to run (prod + dev), test commands/results, every
      decision, known limitations, and unfinished items (none).
- [x] A final git commit exists; nothing was pushed.

### Section 4 parity ticks
1. Scene: sky 0x87ceeb, fog 80-250, hemi + directional, 600x600 grass, 60x60 soil with ridges every 3,
   merged corn every 2x3, 4% pest / 3% disease, 4 materials — `field.ts`.
2. Drone model (body/tank/camera/skids/4 arms/motors/nav lights/spinning props/beam/spray cone) —
   `drone.ts`.
3. Modes MANUAL/AUTO/AUTOMATION/COMPARE, buttons + M, 7-unit rows at y=8, scan radius altitude*0.5,
   claim nearest / hover y=3 / spray 0.8 s, `SCAN DONE: x pest, y disease` — `Game.ts`.
4. Manual flight WASD/Q/E/arrow yaw, speeds 30/12, ease(4), tilt 0.012, clamp 1-30, bob, SPACE/joystick
   spray `treat(1.8)`, ignore keys in inputs — `Game.ts` + `InputState.ts`.
5. Swarm 1-50 clones splitting rows, overview camera (0,95,100), larger particles —
   `applyDroneCount`/`updateCamera`.
6. COMPARE: second field +150, tractor, waypoints, squashed detection, CO2 0.011 kg/s, 1500 smoke,
   C2 chase, scissor split screen, bottom panel text/colours — `tractor.ts`, `Game.render`,
   `ComparePanel.tsx`.
7. Spray: 15000 points, 4 nozzles x 14/frame, gravity 9.8, drag 0.97 — `particles.ts`.
8. HUD status/log/keys/subtitle fade — `StatusBar`, `LogPanel`, `Subtitle`, `pushHud`.
9. Web Serial joystick — `input/joystick.ts` (code-reviewed; no physical board in this environment).
10. Audio synth/SFX/voice gain/ducking/mute/one-shot rate limit — `audio/AudioEngine.ts`.
11. Voice: `voiceLines.json` character-for-character, `say` queue/cooldown/priority/stale, `swNum`,
    ElevenLabs cache, speechSynthesis fallback, stripped subtitles, all triggers — `voice/*`.
12. M-Pesa panel (phone, Enter/button, 36x5 s polling, exact messages, mp* voice lines, "Server not
    running...") — `ui/MpesaPanel.tsx`.
13. API base (`''` / `http://127.0.0.1:2540` for `file:`) and Vite proxies — `api.ts`,
    `vite.config.ts`.
14. Standalone M-Pesa React+TS page, green card, separate entry at `/pay` and 2541 `/` —
    `src/pay/*`, `pay.html`.

### How to run
- Prod (double-click `start.bat`): game at http://127.0.0.1:2540.
- Prod (double-click `mpesa-prompt/start.bat`): standalone M-Pesa page at http://127.0.0.1:2541.
- Dev: `cd backend && ..\.venv\Scripts\python -m uvicorn app.main:app --reload --port 2540`;
  `cd frontend && npm run dev` (proxies `/api` and `/pay` to 2540).
- Tests: backend `python -m pytest -q`, `python -m ruff check .`, `python -m mypy app`; frontend
  `npm run build`, `npx tsc --noEmit`, `npx vitest run`, `npx playwright test` (the Playwright config
  starts uvicorn on 2540 itself).
