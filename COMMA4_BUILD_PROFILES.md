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

The trail source extends the i3 application at `f66e80a4c58380aaa0252c9dd1c1f8cdaea5bb66`. Its two managed processes are a read-only on-road recorder and a Wi-Fi reader for the phone. This feature has an independent pairing code. The earlier local-remote settings prototype stays inactive.

1. With the device powered and ignition off, join the comma and phone to the same private Wi-Fi network. A phone hotspot works if its host can reach connected clients. In the comma four’s Settings → Toggles, enable **record & show trail** and open **pair trail phone**.
2. On the phone, open the displayed address and enter the code. Select **Latest drive** and connect the game while parked, even before the first recorded trip. The first valid motion starts the feed automatically. The phone can display the local route or download a selected drive as a seed archive with no Internet connection. **Show live game here** displays the game from backupstrats.com inside the active phone page when the site is reachable. **Open World’s Fastest in tab** transfers to a separate game tab. Browsers can store the embedded copy in a partition specific to the Wi-Fi origin. A seed download or the separate game tab makes the drive available under the public site’s own origin. Android may suspend background tabs. Returning to the local page resumes transfer, and the comma keeps recording while the phone is away.
3. The next started session with valid calibrated motion and vehicle state begins a drive. Further drives get distinct random IDs. The comma shows a camera-free road view while it has a fresh trail. The native alert and driver-monitoring layers remain active. Loss of a valid trail restores the native road display. Disabling the setting while parked stops capture on subsequent drives. Previously committed drives remain available for export.

The recorder integrates signed wheel speed along the calibrated pitch and heading at the `deviceMotion` event rate. This branch’s estimator obtains attitude from the IMU and camera odometry. A segment’s origin is its first accepted position and heading. Fixed-point X is forward at that origin, Y is right, and Z is up. Elevation and position are relative estimates that accumulate drift. Reverse is recognized from the gear state; standstill fixes the position. Invalid calibration, stale vehicle data, ambiguous moving gear or a motion gap over 500 ms breaks the trail into independent origins. Seed placement can assign each segment its own translation/rotation later.

Samples store elapsed milliseconds, XYZ millimetres and heading milliradians at up to four samples per second. The numeric telemetry includes signed speed, pitch, gear, standstill and pedals, with steering angle and longitudinal acceleration when valid. The predicted path and sufficiently confident model lanes are vehicle-relative XYZ in forward/right/up order. The native view consumes current model geometry. The archive retains at most one geometry observation per second with up to 16 points per line. Image frames, GPS coordinates and delivery identifiers are outside this route format.

The device retains route samples in `/data/world_trails/routes.sqlite3` across restarts. Committed samples are durable independent of the phone. A sudden power loss can lose the current uncommitted batch (normally up to one second). Capture pauses when free space reaches its 2 GiB reserve. Recording resumes with a new drive once space is available. The Wi-Fi browser transfers bounded chunks, and the public page acknowledges received sample indices after local storage succeeds. Absolute map placement requires separate reference information.

From the repository root, run `python3 -m unittest discover -s openpilot/world_trails -p 'test_*.py'` and `node --test openpilot/world_trails/test_phone_client.mjs` for the component and protocol regressions. Physical boot, alert layering, parked pairing, actual car signals, and phone-to-game operation on the architect’s hardware still require observation.
