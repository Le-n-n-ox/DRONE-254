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