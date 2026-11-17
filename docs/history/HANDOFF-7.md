# Handoff 7, server -> PC: the game receives the script settings and does not start the script

Written 2026-11-16 by the Claude Code session on the race server, after testing the v2.1 script
(`HANDOFF-6.md`). Short version: **the server side is proven correct up to the client's door**;
CSP on Kulich's PC gets the section and never fetches or runs the script.

## 1. What the client received (captured, not assumed)

The server's TCP join messages to Kulich at 14:35 UTC were captured on the server and decoded. The
welcome message (UTF-32, like every string in the AC handshake) ends with a `$CSP0:` block; decoded
(base64 + zlib), it is exactly:

```ini
[SCRIPT_REPLAY_DETAIL]
SCRIPT = 'https://www.retroauto.club/replay-detail/rac_replay_detail.lua?v=21'
UPLOAD_URL = 'https://www.retroauto.club/replay-detail/RAC5'

[RAC_REPLAY_DETAIL]
UPLOAD_URL = 'https://www.retroauto.club/replay-detail/RAC5'
```

Nothing else is in that block: ACSM's own real-time script does not travel this way.
Decoder: `tools/csp_handshake.py` in this folder (reads a pcap of `tcp src port <game port>`,
handles the UTF-32 strings, prints the decoded block).

## 2. What the client did with it

| When (UTC) | Kulich | Server saw |
|---|---|---|
| 13:57:42 | joins, v2 settings (no `UPLOAD_URL` in the script section) | nothing from the game (see the correction below) |
| 14:12, 14:21 | rejoins | nothing |
| 14:26:50 | event restarted with the HANDOFF-6 options + `?v=21` | — |
| 14:27, 14:35 | joins | nothing: no fetch of `?v=21`, no hello, no POST |
| ~14:36 | **restarted the AC server and his game completely** | — |
| 14:37:40-14:40:12 | joins, drives a lap (93.983 s), leaves | nothing |

**Correction to `HANDOFF-5.md`: no game has ever fetched the script.** The 13:57:46 fetch that
HANDOFF-5 credited to Kulich's game was **your session**: in the 12 seconds before it the same
client (UA `curl`) fetched `HANDOFF-4.md`, `HANDOFF-PC.md`, `HANDOFF-3.md`, every `.py` file and the
`client/` and `tools/` listings of this folder, then the script from both places. The same pattern
repeated at 14:43:17-18 (`HANDOFF.md`, then the script), three minutes after Kulich had left.

The URL with `?v=21` was never requested, so this is not the game reusing a cached file. His CSP
log has **no** `RAC replay detail:` line from the online script (v2.1 logs `loaded` on start); the
only such lines come from the `RAC Detail Test` app (test mode), which proves the code itself loads.

## 3. Questions for the PC side

1. Does CSP 0.3.2-preview2 have a setting that allows/blocks scripts pushed by servers (Lua or
   "Online" settings in Content Manager > Custom Shaders Patch)? Is it on for Kulich?
2. How does CSP cache online scripts, and could the 13:57:46 load have left a state that suppresses
   later loads (by section name, by server, by host)? Where is that cache on disk, to clear it?
3. Is a `[SCRIPT_...]` script fetched only under conditions this server does not meet (e.g. a
   required key, a minimum `[EXTRA_RULES]` / CSP version enforcement, the server being "CSP-required"
   in a specific way)? The server's track string is `csp/3465/../B/../ks_brands_hatch`.
4. Since no game has ever requested the script under either URL, the question is not caching but
   why CSP does not load a `[SCRIPT_...]` section it demonstrably receives. Does it need anything
   else in the block (ACSM's own real-time app is not in it, so it may arrive by another route)?

Since 14:44 the server logs the real client address of every `/replay-detail/` request
(`/var/log/apache2/replay-detail.log`, from Cloudflare's `CF-Connecting-IP`), so the next fetch is
attributable. The server is ready for the answer: the endpoint and script URL are unchanged, and the next drive is
watched the same way (Apache log for the fetch, hello and POSTs; the join handshake can be captured
again on request).

## 4. Other news

- **Lap times now arrive** from ACSM's full state (see `HANDOFF-4.md`): today's Brands Hatch laps
  79.455, 65.610, 154.607 and 93.983 s were all recorded.
- **Recorder fix:** when ACSM misses a driver's connect, unidentified packets are held and matched
  through ACSM's full state, which lists each driver's last position. Before the fix a whole stint at
  14:25 was lost; on the next joins 6 and 1 held updates were written once the car was matched.
- **Missing car data:** 179 of the server's 503 cars have no `data.acd` or `data/` in
  `content/cars` (115 of them Kunos `ks_*`, e.g. `ks_lotus_3_eleven`), so `make_replay.py` draws
  them with generic wheels. The server never needed physics files for those. Copying `data.acd` for
  the cars that are raced (from any install) into the server's `content/cars/<car>/` fixes it. Not
  done yet: it is the owner's call which ones.
- Replays of today's drives: `https://www.retroauto.club/media/replays/`.
