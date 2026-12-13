# TASK: Make the DRONE 254 drone spray a field by itself, safely, with tests at every step. Work fully on your own.

You are working ALONE through the night. The owners (Stephen Oduor, Lennox Wanyela and Bravin
Kamoye) are away and will NOT answer questions. **Never stop to ask for input, confirmation or
clarification.** When something is unclear, choose the safest option that keeps every existing
feature working. Write the decision down in `AUTONOMY_REPORT.md` and keep going. Keep working until
everything in the "Definition of Done" (§10) passes, or until you have run out of reasonable fixes.
If you are truly stuck on one item, write down exactly why in the report and move on to the next
item. Do not sit idle.

Project root: `C:\Users\Administrator\Desktop\DRONE 254` (Windows 11, PowerShell and Git Bash, WSL
is installed). The path contains a space, so always quote it. The Python backend uses
`backend\.venv`. The frontend is in `frontend\` (Node + npm).

**This is a lot of work. Go slowly and carefully. A small piece that is correct and tested is worth
more than a big piece that is not.** Work in the phases in §8, in order. Run the full check loop
(§9) after every phase, and do not start the next phase until it is all green.

---

## STEP ZERO: Set up the git branches FIRST (before anything else)

Do this before you read, install, back up or change anything. The owners must always be able to go
back to the state the project is in right now, if anything goes wrong.

The repo is on branch `master` right now. It has a remote called `origin`. **Never push to it.**

1. **Check the state.** Run `git status` and `git branch -a` and write the output into
   `AUTONOMY_REPORT.md` later.
   - If there are uncommitted changes, **do not throw them away.** Commit them on `master` with the
     message `Snapshot before overnight work` so they are saved. (`.env.txt` and
     `mpesa-prompt/config.json` are already gitignored, so never force-add them.)
2. **Mark the starting point:** `git tag before-overnight-work`. If that tag already exists, add the
   date and time to the name.
3. **Create the three branches, in this order, from that starting point:**
   1. `main`: an exact copy of the current `master`. If `main` already exists, leave it as it is and
      write that down.
   2. `develop`: created from `main`.
   3. `feature/lennox`: created from `develop`.
4. **Switch to `feature/lennox`.**
5. **Check it worked:**
   - `git branch --show-current` must print `feature/lennox`.
   - `git rev-parse main develop feature/lennox before-overnight-work` must print the same commit
     4 times.
   - If either check fails, fix it before doing anything else.

**Branch rules for the whole night:**
- **Every change and every commit goes on `feature/lennox` only.**
- Never commit to, merge into, rebase, reset or delete `main`, `develop`, `master` or the
  `before-overnight-work` tag. They are the owners' safe copies of the project.
- **Do not merge `feature/lennox` into `develop` or `main`.** The owners will review it and merge it
  themselves.
- Before every commit, run `git branch --show-current` and check that it says `feature/lennox`.
- Subagents work on `feature/lennox` (or a git worktree made from it) and never switch branches.
- Never push, never add or change remotes, never force anything.

**In the final report, tell the owners how to go back,** in plain steps:
- "To see the project as it was before tonight: `git switch main`"
- "To compare everything that changed tonight: `git diff main feature/lennox`"
- "To throw tonight's work away completely: just keep using `main` or `develop` and delete
  `feature/lennox`."

Only when STEP ZERO is done and checked, start Phase A.

---

## 0. The goal, stated honestly

DRONE 254 is meant to connect to a real crop-spraying drone and guide it, so that it sprays a farm
field by itself. Today the project only has an on-screen 3D drone. Its autopilot lives in
`frontend/src/game/Game.ts` (modes MANUAL / AUTO / AUTOMATION / COMPARE), and nothing talks to real
hardware.

**No real drone will be connected tonight.** Your job is to build the complete autonomy system so
that it is ready for a real drone:

1. Field and no-spray-zone definitions.
2. Route planning that covers the whole field.
3. Spray control (pump on/off and flow rate, and tank tracking).
4. A mission state machine (take off, spray, return to refill, resume, return home, land).
5. A safety guard that can override everything.
6. A clean "vehicle" interface with two backends:
   - a **simulated drone** (fully tested tonight)
   - a **MAVLink drone** for ArduPilot/PX4 flight controllers (tested against a simulator or a fake
     MAVLink peer, never against real hardware)
7. An operator screen: plan, preview, approve, start, pause and a big STOP button, with live status.
8. An AI assistant using the NVIDIA API (§5). It turns a farmer's plain request into a mission draft
   and writes a plain-language mission report.
9. A flight log (what was sprayed, where and when) for every mission.

**The design rule that matters most:** the AI never flies the drone. Flying, spraying and safety are
handled by ordinary, predictable, tested code. The AI only drafts plans and writes reports, and a
human must approve every plan before the drone moves. If the AI is down, slow or wrong, the drone
must still work fully without it.

---

## 1. Hard safety rules (never break these)

1. **Back up first.** Before you change anything, copy the whole project folder to
   `C:\Users\Administrator\Desktop\DRONE 254_backup_before_autonomy`. Skip `node_modules`, `.venv`
   and `audio-cache` if the copy is too slow. Skip the backup if the folder already exists. Never
   delete or modify any backup folder.
2. **Never control real hardware.** Do not open any serial port, USB device, radio or network
   address that could be a real flight controller. The only allowed MAVLink endpoints are a local
   simulator (SITL) or a fake peer that you start yourself on `127.0.0.1` / inside WSL. The MAVLink
   vehicle must refuse to connect to anything except `127.0.0.1`/`localhost`/WSL addresses unless the
   setting `DRONE254_ALLOW_REAL_HARDWARE=1` is present. **Never set that setting yourself.**
3. **Secrets.** `.env.txt` holds `ELEVENLABS_API_KEY`, `NVIDIA_API_KEY`, `NVIDIA_BASE_URL` and
   `NVIDIA_MODEL_ID`. `mpesa-prompt/config.json` holds the M-Pesa (Daraja) credentials.
   - NEVER print, log, echo or copy their values into code, tests, commits or reports.
   - Do not edit, rename or move these files. Read new settings through `backend/app/config.py`, in
     the same way the existing settings are read (re-read on every request).
   - The NVIDIA key stays in the backend. It must never be sent to the browser or appear in any API
     response.
4. **Limit paid API calls.**
   - All automated tests must mock NVIDIA, ElevenLabs and Daraja. `respx` is already installed.
   - You may make **at most 15 real NVIDIA calls** in total tonight, only for the live smoke test in
     Phase G. Count them and write the count (not the content of the key) in the report.
   - Run every server you start for testing with `DRONE254_PRELOAD=0`. The only exception is one
     final real start in Phase I (see §6, voice lines).
   - **Never send a real M-Pesa STK push.**
5. **Do not break what exists.** All existing tests must keep passing. The MANUAL, AUTO, AUTOMATION
   and COMPARE modes, the swarm, the joystick, the voice and M-Pesa must keep working as they do now.
   Do not delete `audio-cache/` or any `.mp3` in it. Leave `joystick/joystick.ino`,
   `Farm Drone Sim.html` and `legacy/` untouched.
6. **Git:**
   - Set up the branches exactly as in STEP ZERO, and work only on `feature/lennox`.
   - Commit after each phase passes its checks.
   - **Never push**, never add a remote, never force, never rewrite history, never commit secrets.
   - Add new runtime folders (`missions/`, SITL files, logs) to `.gitignore` before your first
     commit.
7. **Never weaken a test to make it pass.** Do not skip, delete or loosen assertions. If a test
   fails, fix the cause.

---

## 1A. Use your MCP servers and skills

Use the tools you have to work better and check your work. Do not just write code from memory.

**At the very start (Phase A):**
- List every MCP server and skill you have access to.
- Write the list in `AUTONOMY_REPORT.md` with one line each saying whether you will use it, and for
  what.

**MCP servers to use when you have them:**

| Kind of MCP server | Use it for |
|---|---|
| Documentation lookup (for example Context7 or a docs/fetch server) | Check the current, correct usage of pymavlink, MAVLink messages and commands, ArduPilot parameters and SITL, FastAPI WebSockets, pydantic, hypothesis, Three.js and Playwright **before** you write code that uses them. Do not guess at API names or message fields. |
| Browser automation (for example the Playwright MCP) | Open the app at http://127.0.0.1:2540 and click through the MISSION screen like a person would. Take screenshots at each step (plan, preview, approve, spraying, STOP, report) and look at them. Save them in `docs/screenshots/`. This is on top of the automated Playwright tests, not instead of them. |
| Git | Branch, check diffs, and commit after each phase. The rules in §1.6 still apply: never push. |
| Filesystem / shell | Normal file and command work, only inside the project folder and the backup folder. |
| Step-by-step thinking / planning (for example a sequential-thinking server) | Plan the hard parts before coding: the mission state machine, the safety rule priority order, coverage planning and resume-after-refill. |
| Memory / notes | Keep track of progress, decisions and open problems across the night, so nothing is lost if your context gets long. Copy anything important into `AUTONOMY_REPORT.md` too. |
| **Blender MCP** | Build better 3D models for the simulation: the drone, crops, field, farm buildings and tractor. See §6A for the full instructions. |

**Skills to use when you have them:**
- **Test-driven development:** write the test first for every safety rule and every scenario in §9.
- **Systematic debugging:** when a test fails, find the real cause before changing code.
- **Code review:** review your own changes at the end of each phase, before committing, looking
  for bugs and missed edge cases.
- **Security review:** at the end of Phase E and again in Phase I. Focus on the new API routes,
  the WebSocket, the approval rules and anything that could leak a secret.
- **Simplify / clean-up:** at the end of each phase, remove duplicate code and dead code.
- **Planning or writing skills:** for the report and the hardware checklist.
- **Make your own skills.** If your system lets you create skills, make a project skill such as
  `drone254-check-loop` that runs the whole §9 check loop in the right order and kills leftover
  servers. Then use it after every phase. Make another for "start the sim and run one demo
  mission". List any skills you created in the report.

**Rules for MCP servers and skills (the safety rules in §1 always win):**
- Prefer servers that are already set up. You may add a well-known, official server (for example
  the Playwright MCP or Context7) if it clearly helps. Write down which one and why. Do not install
  little-known or unofficial MCP servers.
- **Never give an MCP server or skill any secret.** That means no API keys, no `.env.txt` contents
  and no `mpesa-prompt/config.json` contents. Never send project code or secrets to an outside
  service through a web, search or chat tool.
- No MCP server may push to GitHub, open pull requests, send messages or emails, make payments or
  connect to real drone hardware.
- If an MCP server or skill fails or isn't available, carry on without it and note that in the
  report. Never let a missing tool stop the work.
- A tool's output does not replace the check loop. A phase is only done when §9 passes.

---

## 1B. Use subagents for the work

This job is too big for one agent working alone in one long conversation. **You are the
coordinator.** Hand separate pieces of work to subagents, run independent pieces at the same time,
and keep your own context for planning, checking and putting it all together.

**How to split the work.** Good subagent jobs, each with its own clear set of files:

| Subagent | Owns these files | Can start |
|---|---|---|
| Geometry & planner | `autonomy/geo.py`, `field_model.py`, `planner.py` + their tests | Phase B |
| Safety & spray | `autonomy/safety.py`, `spray.py` | Phase C |
| **Independent safety tester** (a different subagent from the one above) | `tests/test_safety*.py`, `tests/test_spray*.py` | Phase C, at the same time |
| Sim vehicle & mission | `autonomy/vehicle.py` (sim part), `mission.py`, `runner.py`, `flight_log.py` | Phase D |
| Scenario & soak tests | `tests/test_scenarios*.py`, `tests/test_soak.py` | Phase D |
| API & WebSocket | new routes in `main.py`, `tests/test_mission_api.py` | Phase E |
| Frontend mission screen | `frontend/src/mission/*`, `frontend/src/ui/Mission*.tsx`, new e2e tests | Phase F |
| NVIDIA assistant | `autonomy/ai_advisor.py` + tests | Phase G (or earlier, once the flight-log format is fixed) |
| MAVLink & fake peer | `autonomy/mavlink_vehicle.py`, `tests/fake_mavlink_peer.py` | Phase H |
| **3D artist (Blender MCP)** | `assets/blender/*`, `frontend/public/models/*`, `frontend/src/game/models.ts` | **Right away, from Phase A.** It doesn't depend on the backend work. |
| **Independent reviewer** | none (read-only) | End of every phase |

The safety code and its tests must come from **two different subagents**. The tester works from
the rules in §4.6 and §9, not from the safety code. This catches mistakes that one agent would
make twice.

**Before you hand out work:**
- Write the shared contracts yourself first and commit them: the pydantic models (`MissionPlan`,
  `Telemetry`, `FlightLogRecord` and so on), the `Vehicle` interface and the API request/response
  shapes. Subagents build against these and don't change them. If one needs a change, it asks you
  and you decide.

**What every subagent brief must contain** (the subagent knows only what you write):
1. The goal, in a few sentences.
2. The exact files it owns. It must not edit any other file.
3. The contracts it must follow, and the files to read first.
4. The tests that must pass before it reports back, and the command to run them.
5. **A full copy of the safety rules in §1 and the MCP rules in §1A.** Subagents must follow them
   too.
6. What to report back: the files changed, the test results, the decisions made and anything
   unfinished.

**Rules for subagents:**
- **Only you commit.** Subagents never commit, push or switch branches. Use separate git worktrees
  for subagents if your system supports them. Otherwise, never let two subagents edit the same file
  at the same time.
- **Never trust a subagent's report on its own.** After each one finishes, read its changes and run
  the full §9 check loop yourself. A piece of work is only done when your own check run is green.
- Run at most **4 subagents at the same time** so they don't fight over ports, CPU or files. Give
  any subagent that starts a server its own port (for example 2550–2559), and make sure it stops the
  server when done.
- At the end of every phase, give the **independent reviewer** subagent the changed code (not your
  opinion of it). Ask it to look for bugs, missed safety cases and secret leaks. Fix what it finds,
  or write down why a finding is wrong.
- If a subagent fails or comes back with poor work, either send it clear corrections or do that
  piece yourself. Write down what happened in the report.
- Keep a short table in `AUTONOMY_REPORT.md`: subagent, job, files, result, and whether you checked
  it.

---

## 2. What exists today (read these fully before you start)

| Path | What it is |
|---|---|
| `MIGRATION_REPORT.md` | How the current stack was built, and the decisions taken. Read it first. |
| `backend/app/main.py` | FastAPI app on 127.0.0.1:2540: `/api/status`, `/api/info`, `/api/tts`, `/api/sfx`, `/api/check`, `/api/stk`, `/pay` and static files. |
| `backend/app/config.py` | Reads `.env.txt` then `.env`. Follow its pattern for the new settings. |
| `backend/app/security.py` | Origin guard and static-file guard. Every new route (including WebSockets) must go through the origin guard. |
| `backend/app/elevenlabs.py`, `mpesa.py`, `mpesa_server.py` | Voice cache and payments. Do not change their behaviour. |
| `backend/tests/` | pytest suite (with respx mocks). |
| `frontend/src/game/Game.ts` | 3D scene, drone physics, modes, waypoints, the "find untreated plant, then fly and spray" logic, swarm. |
| `frontend/src/game/field.ts` | The 3D field and its plants: `kind` is `ok`, `pest` or `disease`, plus `found` and `treated`. |
| `frontend/src/game/drone.ts`, `tractor.ts`, `particles.ts`, `physics.ts` | Drone model, tractor comparison, spray particles. |
| `frontend/src/ui/*` | React panels. |
| `frontend/src/voice/voiceLines.json` | All spoken lines (Swahili). Every line without `{` must stay cached. |
| `frontend/e2e/smoke.spec.ts` | Playwright end-to-end tests. |
| `joystick/joystick.ino` | ESP32 joystick that sends `x,y,btn` at 115200 baud over Web Serial. |

---

## 3. Assumptions about the real drone (write these in the report)

- The drone's flight controller runs **ArduPilot Copter or PX4**, and the computer talks to it over
  **MAVLink**. Most home-built and many commercial spraying drones work this way.
  - Write in the report: if the team's drone is a closed system (for example a DJI Agras), this
    MAVLink part will not work on it and needs a different SDK.
- The pump is switched by a flight-controller output: a servo or relay channel set with
  `MAV_CMD_DO_SET_SERVO` or `MAV_CMD_DO_SET_RELAY`. The channel and the PWM values for off and full
  flow are settings, not hard-coded.
- A human with the drone's normal RC radio can always take over. **The browser is not a safety-rated
  control link.** In the live mission, the joystick button only means PAUSE.
- Every number about the drone lives in one tracked, non-secret file, `backend/drone_config.toml`,
  with clear comments. Use the defaults below. Mark each one in the file as
  `# PLACEHOLDER - set from the real drone's specification`.
  - **Swath width:** 4.0 m
  - **Overlap:** 10%
  - **Spray height:** 2.5 m above ground (allowed band 1.5–4.0 m)
  - **Spray speed:** 4.0 m/s (max 6.0 m/s)
  - **Transit height:** 10 m (max height 30 m)
  - **Tank:** 10 L
  - **Default application rate:** 10 L/ha (allowed 2–40 L/ha)
  - **Battery reserve:** 30% (hard floor 20%)
  - **Geofence buffer:** 5 m
  - **Minimum separation between drones:** 6 m
  - **Telemetry timeout:** 3 s
  - **Max wind:** 8 m/s
  - **Max mission time:** 25 min per battery

---

## 4. What to build (backend, in `backend/app/autonomy/`)

Write the geometry yourself in pure Python. Fields are simple polygons, so you don't need a binary
geometry library. Use pydantic models for all data. Keep each module small and easy to test on its
own. Run everything on a **virtual clock** so tests can run thousands of times faster than real
time. Tests must never `sleep`.

1. `geo.py`
   - Convert GPS (WGS84 lat/lon) to and from local east/north metres around a home point.
   - Polygon area, point-in-polygon, polygon inset (headland margin), distance from a point to a
     polygon edge, segment/polygon clipping.
   - Handle concave fields and holes.
2. `field_model.py`
   - Field = boundary polygon + named no-spray zones (houses, water, beehives, neighbours' crops) +
     home/landing point + refill point.
   - Load/save as JSON in `backend/fields/`.
   - Ship a `demo` field that lines up 1:1 (metres = 3D units) with the existing 3D field, so the 3D
     view can show live missions. Also accept a pasted list of GPS points, or GeoJSON.
   - Reject invalid fields with a clear message: self-intersecting, fewer than 3 points, zones outside
     the field, or bigger than 50 ha.
3. `planner.py`
   - **Full coverage:** back-and-forth rows at swath width minus overlap. Pick the row direction that
     gives the fewest turns. Inset from the boundary. Split rows around no-spray zones. Plan transit
     legs at transit height that never cross a no-spray zone at spray height.
   - **Spot spray:** visit a list of target points. Start with nearest-neighbour, then improve with
     2-opt.
   - **Swarm:** split the work across N drones into separate areas so they keep their minimum
     separation.
   - Output a `MissionPlan` with waypoints, a pump on/off flag per leg, and estimates of distance,
     time, litres, number of refills and battery swaps.
4. `spray.py`
   - Pump flow (L/min) = rate (L/ha) × swath (m) × ground speed (m/s) × 60 / 10 000. Flow follows
     the actual ground speed.
   - The pump is ON only when all of these hold:
     - inside the field minus no-spray zones
     - on a spray leg
     - inside the height band
     - not turning
     - tank not empty
   - Track the tank level, and the litres sprayed per area.
5. `mission.py`: an explicit state machine:
   - Main flow: `IDLE → PREFLIGHT → ARMING → TAKEOFF → TRANSIT → SPRAYING → (REFILL_RETURN →
     LANDED_FOR_REFILL → RESUME_TRANSIT → SPRAYING …) → RETURN_HOME → LANDING → DONE`
   - Also: `PAUSED` (hover in place, pump off), `ABORT_RTL`, `EMERGENCY_LAND`, `FAILED`.
   - Only listed transitions are allowed. Any other transition raises an error and is tested.
   - Before every refill or battery swap, save the exact resume point (leg + position), so the drone
     continues where it stopped, with no gap and no double spraying.
   - Preflight checklist (all must pass before arming):
     - telemetry fresh
     - GPS fix with enough satellites
     - battery above start level
     - tank level known
     - inside the geofence
     - wind under the limit
     - plan approved by a human
     - no other mission running
6. `safety.py`: an independent guard that runs every tick **after** the mission logic and can
   override it. Each rule is a pure function that returns an action, and each is tested:
   - **Left the field + buffer:** pump off right away, then fly back inside or return home.
   - **Too high or too low:** correct the height. If it can't, return home.
   - **Battery:** return home when the battery is not enough to reach home plus the reserve. Land
     right away at the hard floor.
   - **Telemetry stale past the timeout:** pump off and return home. If the link is still gone,
     ArduPilot's own failsafe takes over (document which flight-controller parameters the team must
     set).
   - **GPS lost:** pump off, hold position, then land.
   - **Wind over the limit:** pause, then return home.
   - **Mission too long:** return home.
   - **Drones too close:** the lower-priority drone holds.
   - **Operator STOP:** pump off within one tick and land where it is. **Never cut the motors in the
     air.**
   - When several rules fire at once, the safest action wins. Write down the priority order.
7. `vehicle.py`: abstract `Vehicle` with `connect`, `arm`, `takeoff`, `goto`, `set_pump`, `hold`,
   `return_home`, `land` and `telemetry()`. Telemetry covers position, height, speed, heading,
   battery, GPS quality, link age and armed state.
   - `SimVehicle`
     - Simple, deterministic physics with a seed: acceleration and speed limits, wind gusts, battery
       drain that depends on load, tank drain.
     - **Fault injection:** low battery, link loss, GPS dropout, wind gust, pump stuck on, pump stuck
       off, drift past the fence.
   - `MavlinkVehicle` (pymavlink)
     - Use GUIDED mode and `SET_POSITION_TARGET_GLOBAL_INT`. Control the pump through the configured
       servo/relay.
     - Check every command against the matching COMMAND_ACK, and retry or fail on timeout.
     - Keep the connection allow-list from §1.2.
8. `detector.py`: a `Detector` interface.
   - `SimDetector` reports sick plants (pest/disease) from the sim field, with settable miss and
     false-alarm rates.
   - `CameraDetector` is a documented stub that returns "not available". Real camera detection
     needs the team's camera and photos, so list it in the report as future work.
9. `flight_log.py`
   - Write one JSONL file per mission in `missions/` (gitignored). Each record holds time, position,
     state, pump, flow, litres and events.
   - Export CSV and GeoJSON (an "as-applied" map). The farmer may need this as proof of what was
     sprayed and where.
10. `runner.py`
    - One async loop at a fixed tick rate (10 Hz) per mission.
    - Only one mission at a time per drone, with a lock.
    - Clean shutdown on server stop: pump off, then hold or return home.

**API (add to `main.py`, all behind the existing origin guard, bound to 127.0.0.1 only):**

- **Fields:**
  - `GET /api/fields`
  - `GET /api/fields/{id}`
  - `POST /api/fields` (validate)
- **Plan:** `POST /api/mission/plan`
  - Returns a plan preview plus a one-time `approval_id`.
  - Does not move anything.
- **Start:** `POST /api/mission/start`
  - Requires a valid, unused `approval_id` for that exact plan.
  - Requires the preflight checks to pass.
  - Refuses if a mission is already running.
- **Mission control:**
  - `POST /api/mission/pause`
  - `POST /api/mission/resume`
  - `POST /api/mission/stop` (STOP = land in place)
  - `POST /api/mission/return-home`
- **Mission data:**
  - `GET /api/mission/status`
  - `GET /api/mission/{id}/log`
  - `GET /api/mission/{id}/export?format=csv|geojson`
- **Live telemetry:** `WS /ws/telemetry` at 5–10 Hz.
- **AI:**
  - `POST /api/ai/plan`
  - `GET /api/ai/summary/{mission_id}`
- **Status:** add `"nvidia": true/false` (key configured or not) to `/api/status`. Do not include
  any other details.
- **Errors:** inputs are validated with pydantic, and every error returns a clear JSON message.

---

## 5. NVIDIA AI assistant (`backend/app/autonomy/ai_advisor.py`)

**Connection:**
- Read `NVIDIA_API_KEY`, `NVIDIA_BASE_URL` and `NVIDIA_MODEL_ID` from config.
- The API is OpenAI-compatible: `POST {NVIDIA_BASE_URL}/chat/completions` with
  `Authorization: Bearer <key>`. Use `httpx`, which is already a dependency.
- **Use the model ID from `.env.txt` exactly as it is.** The comment there warns that reasoning
  models return `content=None`. Treat `None` or empty content as a failure, never as an empty
  answer.

**Feature 1 — Plan from plain words.** The farmer types or says, in English or Swahili, something
like "spray the sick plants in the demo field but keep away from the water tank".
- The model returns JSON only:
  `{action: "survey"|"spray_full"|"spot_spray", field_id, rate_l_per_ha?, skip_zones?: [names], notes}`.
- Validate it strictly with pydantic. Clamp the numbers to the limits in `drone_config.toml`.
- Reject unknown fields or zones with a clear message.
- The result fills in the normal planning form, and **the human still sees the preview and must
  press Approve.** The AI has no path to `/api/mission/start`.

**Feature 2 — Mission report.** After a mission, send the flight-log totals and events (not raw
GPS) to the model, and get back
`{headline, en, sw, stats: {area_ha, litres, duration_min, plants_treated, refills}, warnings: []}`.
- Write `validate_summary()` (`.env.txt` already refers to this name). It checks the shape, **and
  that every number in `stats` matches the flight log exactly**, so the AI cannot make up numbers.
- If it fails validation, use a plain template report built from the log. Mark AI-written Swahili
  in the UI as "AI-generated, please check".

**Reliability:**
- 20 s timeout. Retry once on 429/5xx/timeout with a short backoff, and never retry on other 4xx.
- Strip ```json fences before parsing.
- Cap calls with a setting `NVIDIA_MAX_CALLS_PER_HOUR` (default 30).
- Log only the status code and timing, never the prompt with secrets or the key.
- **Nothing in flying, spraying or safety ever waits on or depends on this module.**

**Tests:** mock every case with respx:
- success
- `content=None`
- invalid JSON
- JSON with the wrong shape
- numbers that don't match the log
- 429 then success
- 500 twice
- timeout
- missing key
- the call cap

---

## 6. Frontend (React + TypeScript, keep `strict`)

1. Add a **MISSION** screen, or a `LIVE` mode next to the existing modes, without changing the old
   modes:
   - **Field picker:** shows a top-down 2D map of the field, no-spray zones, home and refill points.
     Use a canvas in metres. No online map tiles.
   - **Planner form:** action, rate, drones. There is also an "Ask AI" text box that fills the form
     through `/api/ai/plan`.
   - **Plan preview:** shows the route, which legs spray, and the estimated time, litres, refills and
     battery swaps. The **Approve & Start** button is enabled only after the preview loads.
   - **Live view:** state, battery, tank, height, speed, link age, GPS and progress %. The 3D drone
     follows telemetry from `/ws/telemetry`, reusing the existing drone model, and sprayed areas turn
     green.
   - **A big red STOP button that is always visible during a mission,** plus Pause/Resume and Return
     Home.
   - Show the safety events clearly (for example "Battery low – returning home").
   - **After landing:** the report from Feature 2, and buttons to download the CSV/GeoJSON.
2. **Joystick in LIVE mode:** the button means PAUSE. The stick does nothing in a live mission; say
   so on screen.
3. **Voice:**
   - Reuse existing lines where you can.
   - You may add **at most 12 new lines** to `voiceLines.json` (short, simple Swahili, list them in
     the report so the team can check the wording). The cache test must be updated to expect the new
     total.
   - Run all tests with `DRONE254_PRELOAD=0`.
   - In Phase I, start the server once with preload on, so the new lines get cached (at most 12
     ElevenLabs calls). Record the cache count before and after.
4. If the WebSocket drops, the screen must show "Connection lost" clearly within 3 s. The backend
   safety guard already handles the drone side.

---

## 6A. Make the 3D simulation look and behave much better (Blender MCP)

The current 3D view looks basic: simple shapes, flat lighting, a plain field. The owners want it to
look like a real farm with a real spraying drone. Give this job to the **3D artist subagent** (§1B),
which uses the **Blender MCP** to build the models in Blender and export them for the game.

**First check that Blender MCP works:**
- Blender must be running with the Blender MCP add-on connected.
- Test it with a simple call, such as reading the scene info.
- If it isn't available, try to start it for up to 30 minutes. If it still doesn't work, skip the
  Blender part, write down why, and do only the "Better scene in Three.js" items below (they don't
  need Blender).
- Do not let this block the rest of the night.

**Models to build (original designs only):**
- Do not copy any real company's drone, logo or branding (for example DJI), or any game's art.

1. **Spraying drone:**
   - a six- or eight-rotor agricultural drone with folding arms, a tank under the body, a spray boom
     with nozzles, landing legs, a GPS mast and front/back lights
   - **Separate, named parts** so the game can animate them: `rotor_1…rotor_N` to spin, `nozzle_*`
     for where the spray comes out, `tank_fill` to show the tank level, `light_*` for status
     lights.
   - Add a small "DRONE 254" decal.
2. **Crops:** maize plants in 3–4 shape variations and 3 growth stages.
   - Each comes in three looks: **healthy**, **pest** (chewed, holey leaves) and **disease**
     (yellow/brown spots), plus a "treated" look.
   - Keep them light enough to draw thousands at once with instancing.
3. **Field and surroundings:**
   - Soil with rows and furrows, grass edges and a dirt track.
   - A small Kenyan farmhouse with an iron-sheet roof, a water tank (the refill point), a pond (a
     no-spray zone), a few acacia trees, a fence and a landing pad marked "H".
   - Hills in the distance.
4. **Tractor:** a better tractor with a sprayer, for the COMPARE mode. Wheels are separate parts so
   they can turn.

**Export rules:**
- Export as `.glb` files with compression (Draco or meshopt) into `frontend/public/models/`.
- Keep the editable `.blend` source files in `assets/blender/`.
- Keep a Python export script in `assets/blender/export_all.py`, so the team can rebuild all the
  models with one command.
- **Size limits:**
  - drone ≤ 30 000 triangles
  - each crop variant ≤ 1 500 triangles
  - textures ≤ 1024 px
  - all models together ≤ 15 MB
- Units: 1 Blender unit = 1 metre. The drone must be the size of the real drone in
  `drone_config.toml` (about 2 m across).
- Ground level at y = 0, facing the same way as the current drone.
- **Asset licences:** if you use Blender MCP's asset sources, use only CC0 assets (for example Poly
  Haven). Do not use AI model-generation services that cost money or credits. Write every outside
  asset and its licence in `assets/CREDITS.md`.

**Use the models in the game** (`frontend/src/game/models.ts`):
- Load the models with Three.js `GLTFLoader`. The Draco/meshopt decoder files must be served
  locally from the project, not from the internet.
- **If any model fails to load, fall back to the current simple shapes,** so the game always works.
- Draw crops with `InstancedMesh`.
- Check that the static-file guard in `security.py` serves `/models/*.glb` and still blocks
  everything it blocked before.

**Better scene in Three.js** (do these even without Blender):
- A sky and a sun, soft shadows, light fog in the distance, and proper materials and colours.
- Rotors spin with the motor speed, and the drone tilts when it speeds up or turns.
- Status lights: green = spraying, blue = flying, amber = returning, red = STOP or fault.
- **Better spray:** fine mist from each nozzle. It is pushed down by the rotor wash and **drifts
  with the wind**. It only shows when the pump is really on.
- Treated plants change colour gradually.
- The camera can follow, orbit, take a top-down view or a split screen. Show a small on-screen
  compass and a wind arrow.
- A "quality" setting (low/medium/high), so the game still runs on a slow laptop. It picks low on
  its own if the frame rate stays under 30.

**Make the simulation behave more realistically** (backend `SimVehicle`, matching the visuals):
- The drone speeds up and slows down smoothly, and gets heavier with a full tank: more battery
  use, slower climbs.
- **Spray drift:** the sprayed patch on the ground is shifted downwind by about wind speed ×
  droplet fall time.
  - Use the shifted patch in the coverage measurement.
  - **Add a safety rule:** turn the pump off if the drift would carry spray into a no-spray zone or
    outside the field.
  - Add scenario test 15 in §9 for this.
- Battery voltage drops as the charge runs down. Wind has gusts, not just a fixed value.

**Checks for this section:**
- Every `.glb` loads without errors in a Vitest/node test, and has the expected named parts
  (`rotor_*`, `nozzle_*`, …).
- The triangle and size limits are checked by a script, which is part of the check loop.
- The Playwright tests still pass with the new models: page loads with zero console errors and a
  non-blank canvas.
- Add a test that forces a model load failure and checks that the fallback shapes appear.
- **Before and after screenshots:** take screenshots of the same views before you start and after
  you finish. Use the browser MCP or Playwright: overview, close-up of the drone spraying, COMPARE
  mode, and the MISSION screen. Save them in `docs/screenshots/before/` and `docs/screenshots/after/`.
  Look at them yourself, and have the independent reviewer subagent look at them too. Fix anything
  that looks broken: floating objects, wrong sizes, missing textures, too dark.
- Measure the frame time in the browser on the medium setting and write it in the report.

---

## 7. Extra items I want included (treat as part of the task)

- **Hardware bring-up checklist** (`docs/HARDWARE_BRINGUP.md`) for the team, step by step:
  1. Props off on the bench: pump test with water, checking the servo channel and flow at each rate.
  2. Tethered hover.
  3. Geofence test with water only.
  4. A small test field with water only.
  5. Only then use real chemicals.

  Include the ArduPilot parameters to check: FENCE_*, FS_THR_*, FS_GCS_*, BATT_FS_*, RTL_ALT,
  WPNAV_SPEED, servo/relay function for the pump.
- **Rules reminder in the report** (not code): commercial drone use in Kenya needs approval from the
  Kenya Civil Aviation Authority (KCAA). Pesticide use is regulated by the Pest Control Products
  Board (PCPB). Write that the team must check both before real spraying.
- **Resume after a crash of the app:** if the backend restarts during a mission, it reloads the last
  state from the flight log and starts in PAUSED. It never continues on its own.
- **Dry-run mode:** a full mission on the real vehicle interface with the pump forced off. Useful for
  the first real flights.
- **Units:** metres, m/s, litres, hectares, everywhere. Show both GPS and local metres where useful.

---

## 8. Phases (in this order; commit after each green phase)

Order matters: the early phases are the foundation for safety. If time runs out, it is better to
finish B–E fully than to start everything.

- **Phase A — Setup and baseline.**
  - Check that STEP ZERO is done and that you are on `feature/lennox`. Then make the backup and
    update `.gitignore`.
  - Read every file in §2.
  - Run the **existing** full check loop and record the result. If it is not green before you start,
    write down what was already failing and do not "fix" it by changing tests.
  - Write your plan at the top of `AUTONOMY_REPORT.md`.
- **Phase B — Geometry, fields, planner.**
  - Unit tests plus property-based tests (add `hypothesis`, pinned). Generate random convex and
    concave fields with zones and check:
    - every spray leg lies inside the field and outside the zones
    - the rows cover ≥ 98% of the sprayable area
    - no two rows overlap by more than the set overlap
    - waypoints are finite numbers
    - round-trip GPS → metres → GPS error < 1 cm
- **Phase C — Spray controller and safety guard.** A unit test for every rule, every priority clash
  and every edge (exactly at the limit, just over, just under).
- **Phase D — SimVehicle, mission state machine, runner.** The scenario tests in §9 must all pass.
- **Phase E — API, WebSocket, flight log, export.**
  - API tests with the FastAPI test client:
    - approval rules (no approval, a reused approval, an approval for another plan → all refused)
    - one mission at a time
    - origin guard on every new route and the WebSocket
    - the key never appears in any response
- **Phase F — Frontend mission screen and LIVE mode.**
  - Vitest for the pure logic.
  - Playwright end-to-end, using the sim vehicle on the virtual clock, with a speed-up test flag:
    1. plan the demo field
    2. preview shows numbers
    3. approve
    4. state moves to SPRAYING
    5. progress rises
    6. STOP lands it
    7. report and export appear
  - The old end-to-end tests must still pass.
- **Phase G — NVIDIA assistant.**
  - All mocked tests first.
  - Then a live smoke test of at most 15 real calls:
    - one plan request in English
    - one plan request in Swahili
    - one summary of a sim mission

    Each must pass validation, or fall back cleanly.
- **Phase H — MAVLink vehicle.**
  - Install `pymavlink` (pinned). If it won't install on this Python version, write down why and
    build against a small fake MAVLink peer instead.
  - Test with a fake MAVLink peer (a local UDP script you write) that sends heartbeats and ACKs and
    can drop links: arming, GUIDED goto, pump servo command, ACK timeout, link loss, and the
    connection allow-list refusing a non-local address.
  - **Optional, time-boxed to 90 minutes:** try ArduPilot Copter SITL inside WSL and run the full
    demo mission against it with the pump on a servo channel. If it doesn't work in 90 minutes,
    write down how far you got and move on.
- **Phase I — Hardening and handover.**
  - **Soak test:** 300 random seeded sim missions (random fields, wind, and faults at random times).
    It must show **zero safety violations**. Save the seed of any failure as a permanent regression
    test, then fix it.
  - Cache the voice lines as described in §6.3.
  - Write the docs from §7, the final report, and make the final commit.

- **Phase V — Visual upgrade (§6A). Runs at the same time as the others, from Phase A onward,** by
  the 3D artist subagent.
  - Take the "before" screenshots in Phase A, before anything changes.
  - Merge the new models and scene changes after Phase F is green, then run the full check loop.
  - The spray-drift physics and its safety rule go into Phase D (sim) and Phase C (safety rule).
    The 3D artist does not write them.

If a phase is stuck for more than 2 hours on one item, write it down and move to the next item. Do
not move past Phase C or D with failing safety tests. Fix them or stop there and report.

---

## 9. The check loop (run ALL of it after every phase; fix every failure; re-run until clean)

**Backend** (from `backend/`, using `.venv`):
- `python -m pytest -q` (all pass, including the old tests)
- `python -m ruff check .`
- `python -m mypy app`

**Frontend** (from `frontend/`):
- `npx tsc --noEmit`
- `npx vitest run`
- `npm run build`
- `npx playwright test` (from Phase F on)

Before each Playwright run, check that ports 2540/2541 are free. Always kill the servers and
background processes you started.

**Old smoke checks:** keep all the checks listed in `HERMES_MIGRATION_PROMPT.md` §7 passing. That
includes the secret-file 404s, the origin rules and the audio-cache file count not changing during
tests.

**Scenario tests (Phase D on). Each runs on the virtual clock with a fixed seed:**
1. **1 ha rectangle, no faults:**
   - ≥ 98% of the sprayable area covered (measured on a 0.5 m grid: a cell counts as sprayed if it
     was within half a swath of the drone while the pump was on)
   - 0 litres outside the field
   - 0 litres in no-spray zones
   - lands at home, ends in DONE
2. **L-shaped field with a pond no-spray zone:** same checks.
3. **Tank empties mid-field:**
   - returns to the refill point and resumes at the saved point
   - largest unsprayed gap < 1 swath
   - double-sprayed area < 5%
4. **Battery low:** returns home before the reserve is reached and never goes below the hard floor.
5. **Link lost for 5 s:** pump off within 1 tick, return-home started.
6. **GPS dropout:** pump off, hold, then land.
7. **Wind gust pushes it past the fence:** pump off at once, back inside or return home.
8. **STOP pressed:** pump off within 1 tick, lands where it is, motors never cut in the air.
9. **Pause, then resume:** continues the same leg and position.
10. **Spot spray of 20 targets:** each sick target sprayed exactly once, healthy plants never
    sprayed.
11. **Swarm of 3:** work split, all areas covered, drones always ≥ 6 m apart.
12. **Backend restart mid-mission:** comes back in PAUSED with the correct progress.
13. **Pump stuck on outside the field:** detected and reported, mission aborts and returns home.
14. **Determinism:** the same seed gives identical logs.
15. **Crosswind next to the pond:** the pump turns off before drift reaches the no-spray zone, and
    0 litres land in the zone.

**Model checks (Phase V on):**
- every `.glb` loads and has its named parts
- the triangle and size limits script passes
- the fallback test passes

**Secret check:** load the first 8 characters of each key from `.env.txt` into memory only. Grep the
whole repo (tracked files, reports, logs, `missions/`) and confirm 0 hits outside `.env.txt`.

**Rule for failures:** read the error and fix the real cause. If the same failure remains after 5
genuine attempts, put the error output in the report and continue with the other items.

---

## 10. Definition of Done

- [ ] Every check in §9 passes in one final clean run, starting from a fresh build and server start.
- [ ] All 15 scenario tests and the 300-mission soak test pass with zero safety violations.
- [ ] The new 3D models (or, if Blender MCP was not available, the improved Three.js scene) are in
      the game.
  - Before and after screenshots are in `docs/screenshots/`.
  - The fallback works.
  - The size limits pass.
  - `assets/CREDITS.md` lists every outside asset.
- [ ] Subagents were used for the work, and every subagent's result was checked by you with your
      own check-loop run.
- [ ] Existing features and tests still work, and the cache test passes with the new line count.
- [ ] The demo field can be planned, previewed, approved, flown (sim), paused, stopped and reported
      from the MISSION screen in the browser.
- [ ] The MAVLink vehicle passes its fake-peer tests. SITL is either working or its status is
      written down.
- [ ] The AI plan and summary work live (≤ 15 calls used) and fall back cleanly when mocked to fail.
      `validate_summary()` rejects made-up numbers.
- [ ] No real hardware was contacted. No real STK push was sent. No secret values appear anywhere
      except `.env.txt`.
- [ ] `backend/drone_config.toml` exists with every placeholder clearly marked.
- [ ] `docs/HARDWARE_BRINGUP.md` exists.
- [ ] `AUTONOMY_REPORT.md` contains:
  - what was built and how it fits together (with a simple diagram)
  - how to run it
  - the test commands and their final results
  - every decision taken without the owners
  - the assumptions from §3
  - the NVIDIA call count
  - the MCP servers and skills you used (and any you created), and what each was used for
  - the subagent table from §1B
  - the 3D model list with triangle counts and file sizes, and the measured frame time
  - the screenshots from the browser walk-through in `docs/screenshots/`
  - the new voice lines for the team to check
  - known limitations
  - **a clear list of what still needs a human and a real drone before any real spraying**
- [ ] Each phase was committed on `feature/lennox`.
- [ ] `main`, `develop`, `master` and the `before-overnight-work` tag still point at the starting
      commit. Check with `git rev-parse` and put the output in the report.
- [ ] Nothing was merged or pushed. The report tells the owners how to go back.

Begin now with STEP ZERO (the branches), then Phase A. Do not ask any questions.
