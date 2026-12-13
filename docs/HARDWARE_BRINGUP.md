# DRONE 254 — hardware bring-up checklist

**Read this before any real drone flies.** The software in this repository can plan,
preview, approve and drive a *simulated* drone. It is not certified for flight. A human
with a licensed remote controller must always be able to take over. The browser is **not**
a safety-rated control link: during a live mission the joystick button means PAUSE only,
and the stick does nothing.

No real spraying until every step below has been done, logged, and signed off by a second
person. Real drone use in Kenya requires approval from the **Kenya Civil Aviation Authority
(KCAA)**; pesticide use is regulated by the **Pest Control Products Board (PCPB)**. The team
must check both before real spraying.

## 0. Before the bench

- [ ] `backend/drone_config.toml` filled in from the real drone's specification (every
      `PLACEHOLDER` replaced): swath, overlap, spray height band, speeds, tank, battery,
      geofence buffer, telemetry timeout, max wind, max mission time.
- [ ] Pump channel confirmed: servo or relay number, off PWM/value, full-flow PWM/value,
      and a flow test at each rate (litres per minute measured with a bucket).
- [ ] Firmware parameters checked (see §4). Props OFF for all electrical tests.
- [ ] `DRONE254_ALLOW_REAL_HARDWARE` is **not** set. The MAVLink vehicle only accepts
      127.0.0.1/localhost unless the owner deliberately sets it; the project never sets it.
- [ ] MAVLink connection points at a local simulator or a fake peer on 127.0.0.1 during
      development. No real flight controller address in config.

## 1. Props off on the bench: pump test with water

1. Drone on the bench, props off, discharge tube into a bucket, pump channel armed in the
   ground station.
2. Set the pump off; confirm no flow and no servo movement (or relay open).
3. Set full flow; measure litres per minute at the actual spray height/speed the drone will
   use. Compare with `flow_at_full_l_min` and with the computed
   `rate × swath × speed × 60 / 10000`.
4. Repeat at 25/50/75/100% if the pump is variable. Record the measured flow in the log.
5. Check the pump stops within one tick when the operator presses STOP, when the link is
   lost, and when the guard says geofence/battery/wind. Measure the delay.
6. Check the tank level sensor reads sensibly (empty/full/known) and that the mission
   refills at the refill point instead of running dry.

**Pass:** measured flow within ±10% of the computed value for the tested rate, stop delay
< 1 tick (0.1 s) in simulation and < 1 s in hardware, no flow when the pump is commanded off.

## 2. Tethered hover

1. Props on, drone restrained by a tether/straps, no one in the spray pattern.
2. Arm, takeoff to the configured spray height, hold for 60 s.
3. Check attitude, drift, battery drain rate, and that the pump stays off unless the mission
   is spraying in a safe area.
4. Land and disarm. Check the log for unexpected state changes or safety actions.

**Pass:** stable hover within the configured band, no safety fires, battery drain matches the
estimate within 20%.

## 3. Geofence test with water only

1. Small open area, water in the tank, props on, drone low and slow.
2. Fly deliberately toward the fence boundary (with a person on the ground and the RC link
   live). The guard must cut the pump immediately and turn the drone back inside or home.
3. Repeat from the boundary outward, and with wind blowing toward the fence.
4. Confirm the log records the geofence event and the action, and that the drone never
   sprays outside the field + buffer.

**Pass:** pump off before crossing the buffer, return-home or back-inside executed, zero
litres outside the allowed area.

## 4. Small test field with water only

1. Mark a small field (e.g. 20 m × 20 m) with a no-spray zone (a tarp/pond) and a home pad.
2. Create the field in the app (`POST /api/fields`), plan it, preview it, check the route
   covers the field and avoids the zone, then approve and fly with water.
3. Run a full mission: takeoff, spray, refill if needed, return home, land. Check the report
   and the CSV/GeoJSON export against what was actually sprayed.
4. Repeat once with a pause and once with a STOP to confirm resume/landing behaviour.
5. Only if all of the above pass, repeat with a harmless dilute test solution if the
   agronomist approves.

**Pass:** ≥98% coverage of the sprayable area, 0 litres outside/inside the no-spray zone,
clean DONE state, exports consistent with the log, resume point has no gap or overlap.

## 5. Only then use real chemicals

- [ ] Product label, dilution, water volume and re-entry interval checked with the agronomist.
- [ ] PCPB-approved product and correct protective equipment; weather (wind < 8 m/s, no rain)
      confirmed at the time of spraying.
- [ ] KCAA approval/permits for the operation in place.
- [ ] A second person on the ground with the ability to call off the flight.
- [ ] First real-chemical run on the smallest possible area, with a manual abort plan.

## ArduPilot parameters to check (and PX4 equivalents where noted)

- Geofence: `FENCE_TYPE`, `FENCE_ACTION`, `FENCE_RADIUS`, `FENCE_ALT_MAX`,
  `FENCE_BOOTHN`, `FENCE_FENCE_TYPE` (PX4: `NAV_RCL_OBC`, `GF_ACTION`/geofence config).
- Failsafes: `FS_THR_ENABLE`, `FS_OPTIONS`, `FS_GCS_ENABLE`, `FS_GCS_TIMEOUT`,
  `FS_HEARTBEAT_TIMEOUT`, `FS_LEAK`/RX failsafe (PX4: `COM_RC_LOSS_T`, `COM_FAILSAFE_ACT`).
- Battery: `BATT_FS_LOW_ACT`, `BATT_LOW_MUTE`, `BATT_FS_LOW_THRESH`,
  `BATT_ARM_VOLT_MULT`, `BATT_CAPACITY`, `BATT_NOMINAL_CAPACITY` (PX4: `BAT1_*`, `COM_BAT_ACT`).
- Return to launch: `RTL_ALT`, `RTL_SPEED`, `RTL_DESCEND_ALT`, `RTL_RETURN_ALT`.
- Waypoint speeds: `WPNAV_SPEED`, `WPNAV_SPEED_UP`, `WPNAV_SPEED_DN`, `WPNAV_RADIUS`.
- Pump output: set the servo/relay function and PWM calibration so the selected channel is
  the pump (`SERVOx_FUNCTION`, `SERVOx_MIN/MAX`, or `RELAY_PIN`/relay function). Confirm the
  pump is off when the servo is in the fail-safe position.
- MAVLink: `MAV_FORWARD_ARMING_CHECK` as appropriate, `SRx_*` telemetry streams so the
  companion receives position/battery/link at >=5 Hz, and `MAV_X_TARGET`/`GUID` mode setup
  for GUIDED. Set the GUIDED mode id used by `mavlink_vehicle.py`.
- Heartbeat/link: ensure the companion receives heartbeats at >=1 Hz and that
  `FS_GCS_*`/RC loss failsafe is configured so the flight controller itself takes over if
  the companion link is gone. The software guard cannot fly the drone if the link is dead.

## Commands used for bring-up tests

- Simulate only: `DRONE254_PRELOAD=0` server, MISSION screen, STOP, exports.
- Real vehicle: only with the checklist above and the owner's explicit go-ahead; the
  MAVLink backend must be pointed at a SITL or a local fake peer first.

## Known limits of this document

It is a procedural checklist, not a airworthiness or pesticide-risk assessment. It does not
replace the drone manufacturer's manual, local aviation law, or the label on the pesticide.
