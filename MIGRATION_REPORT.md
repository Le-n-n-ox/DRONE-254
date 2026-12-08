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

_To be filled in as phases complete._

## Check log

_To be filled in after each phase._