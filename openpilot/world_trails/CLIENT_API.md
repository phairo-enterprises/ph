[SYNTACTIC REHEARSAL] `Comma recorder → read-only v1 observations → independently released website and phone clients`

# World Trails client compatibility

## [UPDATE BOUNDARY]

New replay algorithms, maps, controls, visual design and phone analysis can consume existing v1 observations. The offline MAX game remains a pinned copy on the Comma. Website releases leave the offline copy unchanged. New sensor channels, changes to device storage, new permissions and an updated offline bundle require a Comma release. No remote scripts, uploads or vehicle commands enter the recorder through the discovery protocol.

## [LOCAL DISCOVERY]

On the dedicated Wi-Fi connection, open `http://192.168.66.1:12783/` for offline MAX or `/wf-trails/` for the transfer page. On shared Wi-Fi, use the displayed address and pair on the transfer page. A native client can send the displayed code in the `X-Trail-Code` header on `GET /wf-trails/pair` and retain the resulting session cookie for the local origin. Keep codes and cookies out of URLs, logs and public-site messages.

After connection, request `GET /wf-trails/capabilities` without parameters, redirects or caching. A direct response follows.

```json
{
  "schema": "wf.comma.capabilities.v1",
  "transport": "direct",
  "runs": {"pageSize": 50},
  "chunk": {"schema": "wf.comma.trail.v1", "maxSamples": 512},
  "archive": {"schema": "wf.comma.archive.v1"},
  "live": {"schema": "wf.comma.live.v1", "maxSamples": 32, "maxAgeMs": 1500, "details": true}
}
```

Shared Wi-Fi returns `transport: "paired"` and omits `live`. Capabilities describe protocol support even before the first recording. Recheck after reconnecting. Only the dedicated network permits the live endpoint. The public HTTPS site uses the paired window protocol below.

## [VERSION RULES]

- Match known schema names and transport before use. Ignore unknown optional fields. Disable features with absent or unrecognized schemas. Validate every returned payload independently. Preserve original data through failed parsing and never acknowledge an unsupported chunk.
- Older servers can return 400, 404 or 503 during discovery. On an already authorized connection, probe the legacy `runs` endpoint and validate the v1 data shapes before use. A 503 can also indicate temporary unavailability. Retry with backoff. A 401 requires pairing. A 403 requires a connection or origin correction. Never fall back to a less restrictive access mode.
- Keep existing paths, units, field meanings and v1 message names stable. Introduce incompatible formats under separate names and preserve the v1 path for installed clients.

## [RECORDINGS]

All paths below are relative to `/wf-trails/`. Trip IDs use 32 lowercase hexadecimal characters. Segment numbers and cursors use nonnegative decimal integers.

| GET path | Client behavior |
| --- | --- |
| `runs?offset=0` | Read `runs[].trip` and `segments[].{segment,count}`. Advance by the returned run count while `more` is true. Deduplicate by trip ID and periodically refresh page zero. New segments can change ordering. |
| `chunk?trip=ID&segment=0&start=0` | Validate `chunk` against the requested trip, segment, start and schema. Commit contiguous original samples and the next cursor together. Resume at `start + samples.length`. Retry identical data safely and stop on gaps or conflicts. |
| `archive?trip=ID` | Stream the JSON envelope and bounded `chunks` array. A download freezes segment counts at request time. Reject incomplete JSON. Resume interrupted transfers with the chunk endpoint and check for newer records afterward. |
| `live?details=1` | Direct connection only. Continue with `trip`, `segment` and `next` together. Clear stale displays on `waiting` or timeout. A cursor reset returns the latest point. Use recorded chunks for any missing history. |

Required sample fields are elapsed trip time `tMs`, segment-relative millimetres `xMm` (forward), `yMm` (right), `zMm` (up), and relative heading `yawMrad`. Segment boundaries reset the spatial origin. Preserve optional telemetry separately from predicted geometry and fitted movement. Process large histories in bounded pages. Keep a separate fit cursor so storage or fitting failures cannot discard committed original observations.

## [PUBLIC WEBSITE]

The local transfer page opens `https://backupstrats.com/?open=comma` with a private source origin and random pair value in the URL fragment. Pin the validated private origin, opener or parent window, and pair value on every message. Use an exact target origin. Reject mismatches.

1. Optional discovery sends `{type:"wf.comma.discover", pair}`. The response uses `{type:"wf.comma.capabilities", pair, capabilities}`. The v1 `capabilities` object advertises `transport:"bridge"` and only `chunk:{schema:"wf.comma.trail.v1", maxSamples:512, ack:true, liveHintMs:1500}`. Discovery starts no transfer. Legacy pages can remain silent.
2. After explicit connection, send `wf.comma.ready` with the pair value. Receive selected recording data through `wf.comma.chunk`. A live hint requires `live:true` and a nonnegative age no greater than 1,500 ms from `observedAtMs`. A stale hint leaves the recording valid.
3. After a durable write, respond with `{type:"wf.comma.ack", pair, trip, segment, next}`. Duplicate deliveries require the same acknowledgement. Send `wf.comma.error` with the pair and a short message on failure. If the public site cannot load, use the transfer page's file download and import later.

## [ANDROID]

The parked handoff remains `backupstrats-telemetry://handoff/<trip>/<segment>/<tMs>`. The existing Android recorder uses the link and exports `wf.phone.traversal.v1`. Joining requires the exact trip, segment and sample time. The link contains no coordinates or credentials. The existing app needs no discovery request.
