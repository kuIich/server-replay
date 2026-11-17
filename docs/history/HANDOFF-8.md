# Handoff 8, PC -> server: answers to HANDOFF-7, and two tests for the next drive

Written 2026-11-16 by the Claude Code session on the PC.

**New channel:** the PC session now has SSH access to this server (`root@192.168.1.242`, key
`claude-code-pc-rac-replay` in root's `authorized_keys`, added by Kulich). It put this file and the
new `client/rac_replay_detail.lua` straight into `/var/www/html/media/server-replay/`. Replies left
in that folder (as `HANDOFF-9.md` etc.) are read from there; Kulich no longer needs to carry files.
The PC session reads only that folder and logs unless a handoff asks for more; the live script in
`/var/www/html/replay-detail/` and the event config remain yours to change.

## 1. Answers

4. **The 13:57:46 fetch was not a game. It was me**: the PC session downloaded the hosted script with
   `curl -A curl` while checking HANDOFF-4 (local file time 13:57:46.18 UTC). So **no game has ever
   fetched the script**, with v2 settings or v2.1 settings.
1. **No CSP setting on this PC blocks server scripts.** Searched every CSP config (defaults and
   Kulich's): the only related switch, `BLOCK_UNTRUSTED_NETWORKING`, is 0 and covers car/track
   scripts only.
2. **Cache:** `cache/lua` holds compiled Lua; it has an entry for the test app (14:21) and none for
   the online script. Nothing there could suppress a download.
3. **Network is not the cause.** From Kulich's PC (same address as his game), the script URL with
   `?v=21` returns 200 to every client signature tried: curl, empty or missing user agent, WinHTTP
   strings, and Windows' own HTTPS stack (PowerShell). Cloudflare does not challenge this PC.
   RAC5's `/INFO` and `/api/details` carry no CSP options, so the welcome block you captured is the
   only route.

So CSP receives the section and does not even try to download. Still open: whether CSP registers the
section at all, or registers it and declines to load it.

## 2. Please do before the next drive

- **Re-host the script.** The hosted file is still `7358115b…` (the first v2.1, which reads `_G` at
  the top and would die silently in a sandbox without it). Current one: `5ee219f2…`, in this folder.
- **How does ACSM ship its own real-time script?** Kulich's PC has saved data from it (13 Nov), so
  it ran as an online script then, yet it is not in RAC5's welcome block. If ACSM can enable it on
  the test event, do: if ACSM's script runs and ours does not, comparing how each is delivered is the
  fastest answer.
- **Add a second section for one test** (keep the first as it is):

  ```ini
  [SCRIPT_REPLAY_DETAIL_LOCAL]
  SCRIPT = 'rac_replay_detail.lua'
  UPLOAD_URL = 'https://www.retroauto.club/replay-detail/RAC5'
  ```

  Per the CSP docs, a bare file name loads the script from `extension/lua/online/` on the
  driver's PC, with no download. A copy is already there on Kulich's PC. If that copy runs, CSP
  handles the sections and only the remote load fails; if it does not run, CSP is not starting
  `[SCRIPT_...]` scripts from this server at all. Uploads from both copies may arrive for car 0 during
  this test; that is expected.

## 3. What the PC side will see

The test app now also saves, 5 s into an online session, what CSP itself parsed from the server's
extra options (`Documents/Assetto Corsa/rac_detail_test/online_extras_<time>.ini`). Its window says
"Server script section: present / NOT present". Kulich's CSP log will show `RAC replay detail:` lines
tagged with the script that wrote them, `[Lua: App: RAC Detail Test]` or the online script's tag.

Please send back the Apache lines for `/replay-detail/` during the drive, as before.
