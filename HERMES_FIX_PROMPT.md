# TASK: Fix and finish the overnight DRONE 254 autonomy work. Work fully on your own.

You worked on this project last night using `HERMES_AUTONOMY_PROMPT.md`. A review this morning found
that a good foundation was built and that the existing tests pass. But **several safety bugs were
found by flying the simulator**, and **large parts of the brief were not done**. Your report says
some of them were done. This prompt lists exactly what to fix and finish.

Everything in `HERMES_AUTONOMY_PROMPT.md` still applies: all safety rules (§1), MCP and skill rules
(§1A), subagent rules (§1B) and branch rules (STEP ZERO). Read it again before you start. Where this
prompt is more specific, this prompt wins.

You are working ALONE. **Never stop to ask questions.** Choose the safest option, write the decision
in `AUTONOMY_REPORT.md`, and keep going.

---

## STEP ZERO: Branch check (do this first)

1. Run `git branch --show-current`. It must say `feature/lennox`. If not, switch to it. Do not create
   a new branch.
2. Run `git status`. If there are uncommitted changes, commit them on `feature/lennox` with the
   message `WIP left over from overnight run`.
3. Tag the current point: `git tag before-fix-round`.
4. Check that `main`, `develop`, `master` and `before-overnight-work` still point at
   `d6003fe3867beac80016e09663603cd710aa4373`. Never change them.
5. **Never push.** A copy of `feature/lennox` was pushed to GitHub (`origin/feature/lennox`), even
   though the brief forbids pushing. Your report says "nothing has been pushed".
   - Do not push again.
   - In the report, write honestly whether you pushed it. If you don't know, say so.

---

## 1. What a review found (all checked by running the code)

Most of these bugs were found by flying the demo field in the simulator with `Mission` +
`SimVehicle` on a virtual clock, outside the test suite. **None of them is caught by the current 279
tests.** This shows that the most important code (`mission.py`, 1 562 lines; `vehicle.py`;
`runner.py`; `flight_log.py`; the mission API) has almost no tests of its own.

### 1.1 Safety bugs: fix these first, in this order

For **each** bug:
1. Write a test that reproduces it, in `backend/tests/test_mission_regressions.py`.
2. Run it and see it fail.
3. Fix the code.
4. See it pass.
5. Never weaken the test.

1. **The drone freezes in the air after an abort or a safety return-home.**
   - `runner.py` puts `ABORT_RTL` in `FINAL_STATES`, so the loop stops ticking as soon as the
     mission enters `ABORT_RTL`.
   - `mission.py` enters `ABORT_RTL` for the "pump stuck on where spray is not allowed" safety rule,
     and for operator abort. In the real app the drone would be left hovering with nobody guiding it
     home.
   - **Fix:** only `DONE` and `FAILED` (and any new landed end states from 1.1.4) are final. The loop
     must keep ticking until the drone is on the ground.
   - **Test:** abort or trigger pump-stuck-on mid-field. The runner must keep going until the drone
     has landed (height ≈ 0) at home.
2. **Abort is refused while spraying.**
   - Calling `mission.abort()` in `SPRAYING` raises
     `IllegalTransition: SPRAYING -> ABORT_RTL`, so `/api/mission/abort` returns 409 at the moment
     it matters most.
   - **Fix:** abort must be allowed from every airborne state (`TAKEOFF`, `TRANSIT`, `SPRAYING`,
     `RESUME_TRANSIT`, `REFILL_RETURN`, `PAUSED`, `RETURN_HOME`).
   - **Test:** do it from each of those states.
3. **After a refill, the drone sprays nothing but reports the field as done.**
   - With a 1 L tank on the demo field (the job needs about 3.4 L), the drone:
     1. goes to refill before spraying anything
     2. comes back
     3. flies every row with the pump off
     4. finishes with `state=DONE`, `progress_pct=100`, `totals.litres_l=0.0` and
        "mission complete"
   - This is the worst kind of bug: the farmer would think the field was sprayed.
   - **Fix:**
     - Refill must only happen when the tank is actually low.
     - After a refill, spraying must start again at the saved resume point.
   - **Test** (scenario 3 in the old brief):
     - total litres ≈ planned litres (±15%)
     - coverage ≥ 98%
     - at least 1 refill
     - largest gap < 1 swath
   - **Add a final check to every mission:** if litres sprayed are far below planned litres
     (< 80%), the mission may **not** end as a clean "complete". It must say clearly what wasn't
     sprayed.
4. **STOP and Return Home are reported as "complete, 100%".**
   - Pressing STOP 60 s into the mission gives `state=DONE`, `progress_pct=100`,
     `message="mission complete"`. Return Home does the same.
   - **Fix:**
     - Progress must be the **real sprayed share** of the field.
     - A mission ended early must clearly say so, for example a final `outcome` of `completed`,
       `stopped_by_operator`, `returned_early` or `aborted_by_safety`.
     - The report (`/api/ai/summary` and the template report) must say how much was left unsprayed.
5. **The drone never disarms after landing.** Telemetry shows `armed=True` at the end of every
   mission, even after it has landed. After touchdown, disarm (the sim refuses to disarm in the air,
   which is correct). Test it.
6. **The telemetry WebSocket accepts any website.** `install_origin_guard` is HTTP-only middleware,
   so `/ws/telemetry` has no origin check. A connection with `Origin: http://evil.example` was
   accepted. Apply the same origin rules to WebSockets (close with code 1008 when not allowed).
   Test allowed and refused origins.
7. **The app's simulated drone hides refills.** `MissionRunner.start` creates
   `SimVehicle(tank_capacity_l=max(10.0, plan.litres_l))`, which makes the tank big enough for any
   job, so refills never happen in the app. Use the tank size from `drone_config.toml`.
8. **A refused start uses up the approval.** `/api/mission/start` marks the approval as used before
   checking whether another mission is running. Check first, then mark it used. Test it.
9. After fixing these, **search the rest of `mission.py` for the same kinds of mistakes**:
   - states that stop the loop too early
   - transitions missing for STOP/abort/safety from any airborne state
   - progress that counts waypoints instead of sprayed area

   Use an independent reviewer subagent for this. Give it the code, not this list.

### 1.2 Parts of the brief that were not done

| Required by the brief | Found this morning |
|---|---|
| 15 scenario tests (§9) | **None exist.** No `test_scenarios*.py`. |
| 300-mission soak test | **Does not exist.** |
| Tests for `mission.py`, `vehicle.py` (SimVehicle), `runner.py`, `flight_log.py` | **None.** |
| API tests for the mission routes and the WebSocket (approval rules, one mission at a time, origin guard, key never in responses) | **None.** `test_api.py` has no mission tests. |
| Backend restart mid-mission comes back in PAUSED | Not tested. |
| `detector.py` (`SimDetector`, `CameraDetector` stub) | **File does not exist.** |
| Frontend Vitest for the mission logic | None. Only the 5 old tests. |
| Playwright e2e for the mission screen | `mission.spec.ts` exists (37 lines), but its results are not in the report. |
| "Connection lost" within 3 s; joystick = PAUSE in LIVE mode; 3D drone follows live telemetry | Not shown or tested. |
| Phase V: better 3D scene (§6A). Blender MCP was unavailable, but the Three.js upgrades were still required | **Nothing in `frontend/src/game/` was changed.** The report says the upgrades were "still delivered". They were not. |
| Spray drift physics + the drift safety rule + scenario 15 | Not done. |
| Before/after screenshots in `docs/screenshots/` | **Folder does not exist.** |
| NVIDIA live smoke test (≤ 15 calls) | 0 calls made. |
| New voice lines (≤ 12) | None. |
| SITL attempt (time-boxed 90 min) | Not attempted, not reported. |
| Final report | Unfinished:<br>• subagent results still say "pending"<br>• appendix empty<br>• no final test results<br>• no Definition of Done checklist<br>• no "how to run" |

---

## 2. Work plan (in this order; commit on `feature/lennox` after each step is green)

1. **Step 1 — Safety bugs** (§1.1, items 1–9). Do these yourself, or with one subagent while an
   independent subagent writes the regression tests. Full check loop. Commit.
2. **Step 2 — Missing backend tests.** Use subagents, each owning its own test files:
   - mission state machine: every allowed transition, and every forbidden one refused
   - SimVehicle: physics limits, fault injection, determinism
   - runner: keeps ticking until landed; clean shutdown
   - flight log: JSONL, CSV and GeoJSON export; restart reload in PAUSED
   - mission API + WebSocket

   Then the **15 scenario tests** exactly as listed in §9 of the old brief, and the
   **300-mission soak test** (random fields, wind and faults, fixed seeds). The soak test must fail
   on any safety violation and print the seed. Save every failing seed as a permanent regression
   test, then fix it.
   - If the full soak test takes more than 5 minutes, mark it `@pytest.mark.soak`. Run it in full
     at least twice tonight, and keep a fast 30-mission version in the normal run.
3. **Step 3 — Missing backend features:**
   - `detector.py`
   - spray drift physics and the drift safety rule (scenario 15)
   - restart-in-PAUSED
4. **Step 4 — Frontend:**
   - Vitest for the mission client/state logic.
   - Make the MISSION screen meet §6 of the old brief:
     - preview, then Approve & Start
     - big STOP always visible
     - Pause/Resume, Return Home
     - safety events shown in plain words
     - "Connection lost" within 3 s
     - the 3D drone follows live telemetry
     - joystick button = PAUSE
     - report + CSV/GeoJSON download
     - the honest outcome from §1.1.4
   - Run Playwright against a live server and put the results in the report.
5. **Step 5 — 3D scene upgrade (§6A of the old brief).**
   - Check again whether Blender MCP is available. If it is, build the models as described there.
   - If not, do **all** of the Three.js improvements anyway: sky, shadows, materials, spinning
     rotors, tilt, status lights, mist spray with drift, crop looks, camera modes, quality setting.
     The fallback to the old shapes must keep working.
   - Take before/after screenshots. The "before" shots can be taken from the `main` branch build.
6. **Step 6 — NVIDIA live smoke test** (≤ 15 real calls, count them), **voice lines** (≤ 12,
   preload once), and the **SITL attempt** (time-boxed to 90 minutes; report how far you got).
7. **Step 7 — Final report.** Rewrite `AUTONOMY_REPORT.md` so it is complete and **true**:
   - **Only claim what you can prove.** For every item, write the test name, command output or
     screenshot file that proves it. If something wasn't done, say "not done" and why. Do not write
     "delivered" for work that isn't in the repo.
   - Fill in:
     - the subagent table with real results
     - the final test counts
     - the Definition of Done checklist (ticked or not, honestly)
     - how to run it
     - what still needs a human and a real drone
   - Add a short section, **"Bugs found in review and how they were fixed"**, listing §1.1 items 1–9
     with the test that now covers each one.

**Check loop after every step:** the full §9 loop from the old brief (backend pytest, ruff, mypy;
frontend tsc, vitest, build, Playwright; secret grep), plus the new scenario tests and the fast soak
test. Kill every server you start. Never skip, delete or weaken a test.

**If you run out of time:** Steps 1 and 2 matter most. A drone that doesn't freeze in the air, can
always be aborted and reports honestly is worth more than a prettier 3D scene. Do not start Step 5
while any safety test from Steps 1–3 is failing.

---

## 3. Definition of Done for this round

- [ ] All 9 items in §1.1 fixed, each with a regression test that failed before and passes now.
- [ ] All 15 scenario tests and the soak test (full 300 run, at least twice) pass with zero safety
      violations.
- [ ] Tests exist for the mission state machine, SimVehicle, runner, flight log, mission API and
      WebSocket.
- [ ] Every item in the §1.2 table is done, or honestly marked "not done" with the reason.
- [ ] The full check loop is green in one final clean run. The output is in the report.
- [ ] `main`, `develop`, `master` and `before-overnight-work` are unchanged. All work is on
      `feature/lennox`. Nothing was pushed, and nothing was merged.
- [ ] `AUTONOMY_REPORT.md` is complete and every claim in it has proof.

Begin now with STEP ZERO, then Step 1. Do not ask any questions.
