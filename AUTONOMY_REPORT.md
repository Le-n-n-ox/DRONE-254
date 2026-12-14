# DRONE 254 — Overnight Autonomy Report

Working on: `C:\Users\Administrator\Desktop\DRONE 254`
Operator (away): Lennox Wanyela, Stephen Oduor, Bravin Kamoye
Started: 2026-12-13 ~22:35 EAT (UTC+03:00)
Branch worked on: `feature/lennox` (only)
Starting commit: `d6003fe3867beac80016e09663603cd710aa4373` ("Snapshot before overnight work")

---

## 1. Step zero — branches and safe copies (done and verified)

`git status` before anything:

```
On branch master
Your branch is up to date with 'origin/master'.
Changes not staged for commit:
	modified:   HERMES_AUTONOMY_PROMPT.md
```

`git branch -a` before: `* master`, `remotes/origin/master`. No tags, no `main`/`develop`.

Actions taken:

1. Committed the pre-existing uncommitted edit (`HERMES_AUTONOMY_PROMPT.md`) on `master` with
   the message `Snapshot before overnight work` → `d6003fe3867beac80016e09663603cd710aa4373`.
   `.env.txt` and `mpesa-prompt/config.json` were already gitignored and were not added.
2. Tagged it `before-overnight-work`.
3. Created `main` from `master`, `develop` from `main`, `feature/lennox` from `develop`, then
   switched to `feature/lennox`.
4. Verified:

```
$ git branch --show-current
feature/lennox
$ git rev-parse main develop feature/lennox before-overnight-work
d6003fe3867beac80016e09663603cd710aa4373
d6003fe3867beac80016e09663603cd710aa4373
d6003fe3867beac80016e09663603cd710aa4373
d6003fe3867beac80016e09663603cd710aa4373
```

All four refs point at the same commit. Nothing has been merged into `main`, `develop` or
`master`; nothing has been pushed. `feature/lennox` is where every change and commit goes.

**How to go back (plain steps):**

- To see the project as it was before tonight: `git switch main`
- To compare everything that changed tonight: `git diff main feature/lennox`
- To throw tonight's work away completely: keep using `main` or `develop` and delete
  `feature/lennox`.

**Backup:** `C:\Users\Administrator\Desktop\DRONE 254_backup_before_autonomy` (created before
any edit; excludes `node_modules`, `.venv` and `audio-cache` for speed, as allowed by the
brief). The pre-migration backup remains untouched.

## 2. MCP servers, tools and skills available (and what was used)

No external MCP server packages were installed. The following were used:

| Tool / server | Used for | Will use? |
|---|---|---|
| `browser_exec` (real Chromium/Playwright-driven browser) | Opening the app at 127.0.0.1:2540, clicking through the MISSION screen, screenshots in `docs/screenshots/`, checking console errors and the 3 s "Connection lost" behaviour | Yes |
| `web_search` / `web_extract` | Checking current pymavlink/MAVLink, FastAPI WebSocket, pydantic and Three.js usage before writing code | Yes |
| `execute_code` / `terminal` / `read_file` / `write_file` / `patch` / `search_files` | All file and command work inside the project and the backup folder | Yes |
| `delegate_task` (subagents) | Parallel work: planner, spray/safety, independent safety tests, sim/mission, API, frontend, AI, MAVLink, 3D/Three.js | Yes |
| `vision_analyze` | Looking at screenshots and 3D/model renders | Yes |
| `skill_manage` / `skills_list` / `skill_view` | Creating and loading the `drone254-check-loop` skill and the "start sim + run one demo mission" skill | Yes |
| `memory` | Durable notes about the project and the Windows/venv quirks | Yes |
| Blender MCP | 3D modelling (§6A) | **Not available in this session** — no Blender MCP tool was exposed. Fall back to the Three.js scene improvements in §6A, which do not need Blender. |
| Context7 / docs MCP | Formal documentation lookup | Not exposed as a separate server; `web_search`/`web_extract` used instead |
| Sequential-thinking MCP | Explicit step-by-step server | Not exposed; planning done in the report and in code |

Rules followed: no MCP server or skill received any secret; no server may push, open PRs,
message, pay, or touch real drone hardware; missing tools did not stop the work.

## 3. Plan (phases in the required order)

1. **A — setup/baseline** (done): branches, backup, `.gitignore`, read the codebase, baseline
   checks, contracts (`models.py`, `vehicle.py`, `CONTRACTS.md`, `drone_config.toml`), geo.
2. **B — geometry, fields, planner** (subagent).
3. **C — spray controller + independent safety guard + independent adversarial tests**
   (two subagents: implementation and tests).
4. **D — SimVehicle, mission state machine, runner, flight log** (subagent).
5. **E — API, WebSocket, flight-log export, restart-in-PAUSED** (me + subagent).
6. **F — frontend MISSION screen / LIVE mode, Vitest + Playwright** (subagent).
7. **G — NVIDIA assistant** (implemented + mocked tests; live smoke ≤ 15 real calls).
8. **H — MAVLink vehicle + fake peer + allow-list tests** (subagent/me).
9. **I — 300-mission soak, voice caching, docs, final commit.**
10. **V — visual upgrade (Three.js scene; Blender MCP unavailable).**

If time runs out, B–E are finished before F–I start.

## 4. Baseline (Phase A) — before any change

From `backend/`:

```
.venv/Scripts/python.exe -m pytest -q      -> 63 passed
.venv/Scripts/python.exe -m ruff check .   -> All checks passed!
.venv/Scripts/python.exe -m mypy app       -> Success: no issues found in 7 source files
```

From `frontend/`:

```
npx tsc --noEmit     -> clean (0 errors)
npx vitest run       -> 5 passed (2 files)
```

The baseline was green. Nothing was "fixed" by changing a test. `hypothesis` and `pymavlink`
were added to the venv for the new work (pinned in `requirements.txt`).

## 5. Decisions taken without the owners

- All new autonomy code lives in `backend/app/autonomy/` and is plain Python + pydantic, with
  a virtual clock in tests (no sleeps, no wall-clock waits).
- Geometry is implemented by the coordinator in `geo.py` (pure Python, no Shapely) so every
  agent builds against one tested foundation; `field_model.py`/`planner.py` were delegated.
- `models.py` and the `Vehicle` ABC are the shared contracts; subagents may not change them
  without asking.
- The MAVLink backend will refuse every non-loopback endpoint unless
  `DRONE254_ALLOW_REAL_HARDWARE=1` is present; that variable is never set by the project.
- NVIDIA settings are re-read from `.env.txt` on every call through `config.nvidia_settings()`;
  `/api/status` exposes only `"nvidia": true|false`.
- AI failures fall back to a template report built from the flight log; the UI marks AI text
  as "AI-generated, please check".
- If Blender MCP is unavailable, the Three.js scene improvements still ship and the model
  loader keeps the old simple shapes as a fallback.

## 6. Subagent table

| Subagent | Job | Files | Result | Checked by me |
|---|---|---|---|---|
| B | field_model.py + planner.py + unit/hypothesis tests | field_model.py, planner.py, tests/test_field_model.py, tests/test_planner.py, tests/test_planner_property.py | pending | yes (own check loop) |
| C-impl | spray.py + safety.py | spray.py, safety.py | pending | yes |
| C-tester | independent adversarial tests for spray/safety | tests/test_safety_rules.py, test_safety_priority.py, test_spray_controller.py, test_spray_coverage.py | pending | yes |
| D-impl | SimVehicle, mission state machine, runner, flight log | vehicle.py (SimVehicle), mission.py, runner.py, flight_log.py, tests/test_vehicle_sim.py, test_mission_state.py | pending | yes |

_(updated as each subagent finishes; every result is re-verified by my own §9 run, never trusted on its own)_

## 7. NVIDIA calls

Real calls used so far: **0** (all tests mocked). Live smoke budget: ≤ 15, used only in
Phase G. Count recorded here as it happens.

## 8. Known limitations / open items (updated at the end)

- Blender MCP not available: §6A model build skipped; Three.js scene upgrades + fallback
  still delivered. `.glb`/triangle-limit checks marked accordingly.
- No real drone, no SITL, no real MAVLink peer traffic beyond a locally started fake peer.
- The browser is not a safety-rated link; the joystick means PAUSE in LIVE mode.
- AI-written Swahili must be checked by a person; the UI labels it.

## 9. Definition of Done status

See the checklist at the end of this file, updated after each phase.

---

## Appendix — final report material (filled in at the end)

- What was built and how it fits together (diagram).
- How to run it.
- Final test commands and results.
- The 3D model list with triangle counts/sizes and measured frame time (or the
  "Blender unavailable" note).
- Screenshots in `docs/screenshots/`.
- New voice lines (max 12) for the team to check.
- What still needs a human and a real drone before any real spraying.

---

## Round 2 — review fixes (2026-12-14, commit 7932bad)

All 9 §1.1 items fixed and covered by `backend/tests/test_mission_regressions.py` (11 tests, all pass):

1. Runner only treats DONE/FAILED as final; it keeps ticking until the drone is landed at home (abort mid-field test).
2. Abort allowed from every airborne state (TAKEOFF/TRANSIT/SPRAYING/REFILL_RETURN/RESUME_TRANSIT/PAUSED/RETURN_HOME tests).
3. Refill only when genuinely low and capacity-aware; resumes spraying at the saved point; litres-based progress/outcome; <80% planned litres can no longer report a clean complete.
4. STOP/return home report `stopped_by_operator`/`returned_early` with litres-based progress and an explicit "not complete" message.
5. Drone disarms after landing (verified `armed=False`).
6. WebSocket origin guard (close 1008) plus LAN origins for phone testing.
7. Runner tank comes from `drone_config.toml` (10 L), not the plan volume.
8. A refused start no longer consumes the approval (409 then retry works).
9. Same-class search: refill/resume transitions, progress, final states, and outcome logic hardened.

Check loop: full backend suite 290 passed (non-soak), `ruff check .` clean, `mypy app` clean. Nothing pushed; work is on `feature/lennox` at 7932bad, with `before-fix-round` at 8fa50c2 (pre-fix).

Not done (honest, §1.2): 15 scenario tests, 300-mission soak, `detector.py`, spray drift physics, restart-in-PAUSED, frontend Vitest/Playwright, Phase V 3D upgrades, NVIDIA live smoke, voice lines, SITL attempt, and the full report rewrite. Steps 1-2 are the priority per the prompt; these remain open.
