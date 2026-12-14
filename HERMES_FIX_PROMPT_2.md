# TASK: Round 2. Fix the new problems found in review, then finish the rest of the brief. Work fully on your own.

You finished Step 1 of `HERMES_FIX_PROMPT.md` (commit `7db6b10`). A review this morning checked your
work by flying the demo field in the simulator, on a virtual clock, and measuring the results.

**Still in force:** `HERMES_AUTONOMY_PROMPT.md` (safety rules §1, MCP/skills §1A, subagents §1B,
branch rules) and `HERMES_FIX_PROMPT.md`. Where this prompt is more specific, this prompt wins.

**Do not stop after one step and hand back.** Last time you stopped after Step 1. This time, keep
going through every step below, in order, committing after each green step, until everything is
done or you have truly run out of time. Never stop to ask questions.

---

## STEP ZERO: Branch check

- You must be on `feature/lennox`. Commit any leftover changes with the message
  `WIP before round 2`.
- Tag the current point: `git tag before-fix-round-2`.
- `main`, `develop`, `master` and `before-overnight-work` must still be at `d6003fe`. Never change
  them.
- Never push, never merge.

---

## 1. What the review confirmed is fixed (do not redo these)

- Abort works from SPRAYING, and the drone flies home and lands.
- STOP lands in place and reports `stopped_by_operator` with the real share sprayed.
- The drone disarms after landing.
- A WebSocket from a foreign origin is refused.
- The runner keeps ticking until landed.
- A refused start keeps the approval usable.
- 290 backend tests pass; ruff and mypy are clean.

---

## 2. New problems found (fix all of these first: Step 1 of this round)

Measured on the demo field (planned 3.37 L at 10 L/ha over about 0.34 ha):

| Tank | Litres sprayed | Rate actually applied | Refills | Expected refills | Result |
|---|---|---|---|---|---|
| 10 L | 3.83 L | **+14% over** | 0 | 0 | completed |
| 2 L | 4.29 L | **+27% over** | **4** | 1 | completed |
| 1 L | 4.60 L | **+37% over** | **9** | 3 | **landed in the field 59 m from home on "battery at hard floor"**, after "mission time limit". Reports `returned_early` but **progress 100%**. Coverage 97.2%. |

In every run, the pump was on for 4–10 ticks while the drone's position was **outside the field
boundary or inside a no-spray zone**.

For each item: write a test that fails, fix the code, see the test pass. Never loosen a test.

1. **Battery and the 25-minute limit make every real-size field fail.** These are the most
   important items.
   - There are no battery swaps in `mission.py` at all. `max_mission_time_s=1500` is checked
     against the **whole mission time** (`mission.py` ~line 1251). The brief says
     **25 min per battery**.
   - The demo field is only 0.34 ha. Any real field of 1 ha or more will always be cut short or
     land in the field.
   - **Fix:**
     - When the drone lands to refill, it also swaps the battery if the battery is not enough for
       the next stretch plus the reserve. The sim resets to 100%.
     - Count the swaps in `totals.battery_swaps`.
     - The time limit is per battery: the timer resets at each swap.
     - Plan refill and swap stops together, so the drone never has to make an extra trip.
   - **Tests:** a 3 ha field with a 10 L tank:
     - completes with coverage ≥ 98%
     - battery swaps ≈ the planner's estimate (±1)
     - the drone never goes below the battery reserve during normal work
2. **The drone hit the battery hard floor and landed in the field.**
   - The reserve rule must send the drone home **before** the reserve is reached. Base it on the
     distance home plus a margin, not a fixed %.
   - Hitting the hard floor must only happen in a fault test (for example, a sudden battery fault),
     never in a normal mission.
   - This is scenario 4 of the brief. Add it now.
3. **Too much chemical is sprayed (+14% to +37%).** Find the real cause. Possible causes:
   - the pump runs while speeding up or slowing down at row ends
   - flow doesn't follow actual ground speed
   - rows overlap again on resume after a refill
   - the pump turns on before the drone is back on the line

   **Requirements:**
   - the applied rate (litres ÷ area actually covered) is within **±10%** of the requested L/ha,
     for any tank size
   - double-sprayed area < 5%
   - refills = ceil(planned litres ÷ tank) − 1 (±1)
4. **Refills happen too early.** Refill only when the tank can't finish the next spray stretch.
   Count the expected refills as in item 3.
5. **The pump is on outside the field or inside no-spray zones.** It must be **0 ticks**.
   - Check against the drone's actual position, not only the planned line. If the drone overshoots
     a row end or drifts, the pump goes off first.
   - Test on the demo field and on the L-shaped field with the pond.
6. **Progress contradicts the outcome.** `returned_early` with `progress_pct=100` is wrong.
   - **Measure progress as the share of the sprayable area actually covered:** a 0.5 m grid, where
     a cell counts if it was within half a swath of the drone while the pump was on. Do not use
     litres, because over-spraying makes litres-based progress lie.
   - Put this coverage grid in one shared helper (for example `autonomy/coverage.py`), used by the
     mission, the flight log, the report and all the tests.
7. **The regression tests are too loose.** `test_refill_tank_sprays_and_completes` allows up to
   1.5× the planned litres and never checks coverage. Tighten it to the brief:
   - litres within ±10%
   - coverage ≥ 98%
   - largest gap < 1 swath
   - 0 pump ticks outside the field

   Also add the test that `HERMES_FIX_PROMPT.md` §1.1.1 asked for and is missing: **pump stuck on
   outside the field → ABORT_RTL → the drone flies home and lands** (use `SimVehicle.inject`).
8. **An unrequested security change.** You added the hard-coded addresses `http://192.168.1.8:2540`
   and `:5173` to `ALLOWED_API_ORIGINS` in `security.py`. That is a home-network address that can
   change and belong to any device. Any page from that address could then start or stop missions.
   - Remove it.
   - If testing from a phone is wanted, add an optional setting `DRONE254_EXTRA_ORIGINS`, **empty by
     default**, read through `config.py`, and document it in the report.
   - The server must still bind to `127.0.0.1` only.
   - Never make changes the brief didn't ask for without writing them down as a decision.
9. **A slow wall-clock test.** `test_runner_keeps_ticking_until_landed_after_abort` starts a real
   thread and waits in real time. The backend run went from about 10 s to about 58 s, and this kind
   of test can fail randomly.
   - Rewrite it on the virtual clock (call `run_mission` directly with a `VirtualClock`).
   - Keep the normal (non-soak) test run under about 20 s.

Commit as `Round 2 step 1: battery swaps, rate accuracy, coverage-based progress, pump containment`,
after the full check loop is green.

---

## 3. Then continue with everything still open, without stopping

Do these in order, as described in `HERMES_FIX_PROMPT.md` §2 (Steps 2–7). Commit after each step.

1. **Step 2 — Tests:**
   - the mission state machine (every allowed and forbidden transition)
   - SimVehicle
   - runner
   - flight log (JSONL, CSV, GeoJSON)
   - the mission API and WebSocket
   - **all 15 scenario tests** (from §9 of `HERMES_AUTONOMY_PROMPT.md`, using the shared coverage
     helper)
   - the **300-mission soak test**: run it in full at least twice, with a fast 30-mission version in
     the normal run
   - Save every failing seed as a permanent regression test.
2. **Step 3:**
   - `detector.py` (`SimDetector` + `CameraDetector` stub)
   - spray drift physics + the drift safety rule (scenario 15)
   - restart mid-mission comes back in PAUSED
3. **Step 4 — Frontend:**
   - Vitest for the mission logic
   - The MISSION screen complete, as in §6 of the brief:
     - preview, then Approve & Start
     - big STOP always visible
     - Pause/Resume, Return Home
     - safety events in plain words
     - "Connection lost" within 3 s
     - the 3D drone follows live telemetry
     - joystick button = PAUSE
     - the report and downloads
     - the honest outcome and the real coverage %
   - Playwright run against a live server, results in the report.
4. **Step 5 — The 3D scene upgrade (§6A of the brief).** Check again for Blender MCP. If it is
   missing, do all the Three.js improvements anyway. Take before/after screenshots in
   `docs/screenshots/`.
5. **Step 6:**
   - NVIDIA live smoke test (≤ 15 real calls, count them)
   - voice lines (≤ 12, preload once)
   - SITL attempt (time-boxed to 90 minutes)
6. **Step 7 — The final report.** Rewrite `AUTONOMY_REPORT.md`: complete and true, with proof for
   every claim. Include:
   - a section "Bugs found in review and how they were fixed", covering both rounds and naming the
     test that now covers each bug
   - a results table like the one in §2 above, re-measured after your fixes, for tanks of 10 L, 2 L
     and 1 L and a 3 ha field: litres, applied rate, refills, battery swaps, coverage %, pump ticks
     outside, outcome

Do not start Step 5 (3D) while any safety, scenario or soak test is failing.

---

## 4. Definition of Done for this round

- [ ] All 9 items in §2 fixed, each with a test that failed before and passes now.
- [ ] Re-measured table:
  - applied rate within ±10%
  - refills and battery swaps as expected
  - coverage ≥ 98%
  - 0 pump ticks outside the field or in no-spray zones
  - no hard-floor landing in any normal mission
- [ ] 15 scenario tests and the full 300-mission soak test (run twice) pass with zero safety
      violations.
- [ ] Everything else in `HERMES_FIX_PROMPT.md` §3 is done, or honestly marked "not done" with the
      reason.
- [ ] The full check loop is green in one final clean run. The output is in the report.
- [ ] Branch rules kept: all work on `feature/lennox`, nothing pushed or merged, safe branches
      unchanged.

Begin now with STEP ZERO, then §2. Keep going until the end. Do not ask any questions.
