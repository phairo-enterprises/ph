# Comma 4 experimental build profile
Source baseline: phairo-enterprises/ph @ comma4-accord26-fingerprint-v1

## Current included code
- Fixed HONDA_ACCORD_11G platform selection for 2026 Honda Accord EX-L Hybrid.
- Standstill guard in the Mici UI transition logic.
- Experimental local-network remote components: controller.py, web.html, ui_panel.py and unit tests.
- Standalone MAX! kernel prototypes: canonical event serialization, nested input contexts, 4/26-direction quantization, basic deterministic motion, proof chain and replays.

## Feature state and exclusions
- The local Wi-Fi remote is **not activated**. Integration into the process manager and touchscreen settings menu was not completed. The files are included for development, not presented as a working remote-control interface.
- The MAX! kernel is a standalone research module, not connected to vehicle control.
- No changes to Honda steering/braking CAN logic, no driver monitoring bypass.
- No corner-alert system.
- Source boot on the actual Comma 4 and on-vehicle behavior remain untested.

## Version profiles
i1 = platform fingerprint override only.
i2 = platform fingerprint override + Mici standstill UI fix.
i3 = i2 + independent MAX kernel prototypes + isolated local Wi-Fi remote prototype source/tests.

Installer publication workflow verifies the target Git repository, branch ref, ELF architecture, embedded strings and downloaded bytes. Physical startup is a distinct test.

## World’s Fastest trail build

The trail source extends the i3 application at `f66e80a4c58380aaa0252c9dd1c1f8cdaea5bb66`. The branch runs a read-only on-road recorder, a phone web server and a supervisor for the comma’s dedicated Wi-Fi network. The optional shared-network transfer has a separate pairing code. The dedicated AP uses a per-boot NetworkManager UUID rule during transitions. Matching stored Wi-Fi profiles move to manual activation. The supervisor retains credential material and never explicitly restores an outside network. The earlier local-remote settings prototype stays inactive.

1. While parked, open **Settings → Toggles** on the comma four. Enable **record & show ball** and **direct trail Wi-Fi**, then open **pair trail phone**. Scan the first QR with the phone and accept the system prompt to join the comma’s own network. The QR supplies a persistent random Wi-Fi key. The phone can remember this network. Tap the comma’s pairing card for the second QR, which opens the game at `http://192.168.66.1:12783/`.
2. The comma serves the packaged public World’s Fastest game directly. Its local motion feed runs without a router, an Internet connection, an account, or a typed pairing code. The dedicated network carries local game traffic only. Android controls Wi-Fi selection and the cellular route for other phone apps.
3. Car mode maps the current drive to a Gravy Guy ball. With the second avatar enabled, normal controls move the second ball. Car mode and the second avatar can each run alone. Switching off car mode stops the game from consuming vehicle motion. The recorder on the comma has its own setting.
4. The camera-free comma view shows a ball behind the original HUD, driver-monitoring indicators, and alerts. **Show predicted road** and **show drive inputs** add the selected detail. When motion is missing or stale, the ball stays on screen with a waiting indicator and the telemetry overlays clear. The game likewise defaults to a ball. Measured gas/brake pedal flags and signed, active software acceleration/deceleration requests have separate labels. Reverse motion uses the reverse gear indication together with nonzero signed speed. This build has no verified bumper-distance feed for the Accord.
5. Inside **Driving trails**, expand **Recorded drives on the comma** to import or download a saved drive. A phone joined through the dedicated Wi-Fi QR can read its history without a second code. The legacy shared-network workflow also supports explicit handoff to backupstrats.com and JSON file import/export. Live car mode only follows current observations. The recorder continues saving during phone disconnections.

The recorder integrates signed wheel speed along the calibrated pitch and heading at the `deviceMotion` event rate. This branch’s estimator obtains attitude from the IMU and camera odometry. A segment’s origin is its first accepted position and heading. Fixed-point X is forward at that origin, Y is right, and Z is up. Elevation and position are relative estimates that accumulate drift. Reverse is recognized from the gear state; standstill fixes the position. Invalid calibration, stale vehicle data, ambiguous moving gear or a motion gap over 500 ms breaks the trail into independent origins. Seed placement can assign each segment its own translation/rotation later.

Samples store elapsed milliseconds, XYZ millimetres and heading milliradians at up to four samples per second. The numeric telemetry includes signed speed, pitch, gear, standstill and pedals, with steering angle and estimated longitudinal acceleration when valid. Active longitudinal control requests are recorded separately when fresh. Each value retains its source meaning. The predicted path and sufficiently confident model lanes are vehicle-relative XYZ in forward/right/up order. The native view consumes current model geometry. The archive retains at most one geometry observation per second with up to 16 points per line. Image frames, GPS coordinates and delivery identifiers are outside this route format.

The device retains route samples in `/data/world_trails/routes.sqlite3` across restarts. Committed samples are durable independent of the phone. A sudden power loss can lose the current uncommitted batch (normally up to one second). Capture pauses when free space reaches its 2 GiB reserve. Recording resumes with a new drive once space is available. The Wi-Fi browser transfers bounded chunks, and the public page acknowledges received sample indices after local storage succeeds. Absolute map placement requires separate reference information.

### MAX driving replays

The browser measures the drive in the segment’s forward, right and up coordinates. A background worker fits a vehicle movement component and virtual controls to the measured path. It checks horizontal position, elevation and heading at each observation. The component and its timed controls reproduce the drive between observations, including during turns, acceleration and reverse. The phone can resume fitting from its last confirmed archive offset while the live avatar continues following the car.

Open **Driving trails** and select a saved segment to replay. **Movement fit** shows the measured and replayed displacement from the segment start and the endpoint error. **Export selected drive** produces a SHA-256-sealed MAX replay that can be imported on another browser. **Download original capture** retrieves the device’s sensor archive for later fitting.

The local candidate direct phone release is World’s Fastest Build `dc8d8217ca9a`. The embedded `openpilot/world_trails/offline-site.zip` has SHA-256 `6d01caa7d9f742cb2e5e4dc426a606755581b8f2a6236567b69047b99bd769bc`. From the matching website release, `node tools/build-map-stream.mjs --check` verifies the public release, and `python3 tools/package-comma-game.py offline-site.zip` reproduces the device bundle.

From the repository root, run `python3 -m unittest discover -s openpilot/world_trails -p 'test_*.py'` and `node --test openpilot/world_trails/test_phone_client.mjs` for the component and protocol regressions. Physical boot, alert layering, parked pairing, actual car signals, and phone-to-game operation on the architect’s hardware still require observation.

## December 11 local assembly

Shared MAX commit `f4d6ce646a3e5eedb4c8503094438cf194893cf9` builds on `04e110da89dbc8df8bf1acd6dfe0ee2d58452e58`.
Manifest SHA-256 `f63d10a23f6215cb4904d189bd71f5c9a0ac730894635e086ac7d8ef1c689e68`.
The ZIP contains 523 manifest entries and four support files. The complete December 11 viewer includes the
parked Android handoff and Axiom Gauge modules from the earlier proposal. Enable vehicle details for
the parked endpoint. Pairing, native displays and physical startup remain unverified.

Raw transfer acknowledges committed original observations. A delayed fit can resume from retained observations.
The direct-only radio policy prevents fallback to saved local Wi-Fi by disabling automatic selection for eligible
profiles. Explicit manual maintenance remains available. Saved credentials stay in NetworkManager.

The offline assembly preserves the Accord platform on AGNOS. Only an explicit PC replay accepts a fixture.
Pitch spread retains 40 degrees. The candidate yaw change threshold reserves 0.005 radians inside each valid yaw
endpoint, approximately 18.8068 degrees of spread. The Honda static envelope and sensor rejection policy remain intact.
A new threshold requires independent physical validation before any driving use.
