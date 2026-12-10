// THE release moment (Story 18.8). This is the ONE place it is written down.
//
// 10 December 2026, 09:00 in Lisbon, which is 09:00 UTC (Lisbon and London are
// on UTC in December). Everything else reads it:
//   - src/worker.js imports it and marks every page "out" from this moment on,
//     so the same URL flips with no redeploy and no JavaScript;
//   - scripts/build_launch.py reads it and writes every date, every "comes to"
//     and "out now" line, and the countdown's data-release attribute into the
//     pages; its --check mode fails CI when any page carries the date or a
//     launch phrase it did not generate.
// Change the moment here, run `python3 scripts/build_launch.py`, commit both.
//
// 2026-12-10 (Ra'uf): the stores had not approved the game by the planned
// moment, so the date is NOT known. RELEASE_DATE_KNOWN = false makes every
// "pre" line say "Coming any day" with no date, time or countdown, and
// RELEASE_UTC_MS is parked far ahead (31 Dec 2027) so the site stays "pre".
// When both stores are ready: set the real moment (or the current time to go
// out at once), set RELEASE_DATE_KNOWN = true, rebuild, deploy.
export const RELEASE_UTC_MS = 1830211200000;
export const RELEASE_DATE_KNOWN = false;

// "pre" before the moment, "out" from the moment itself onwards.
export function launchState(nowMs) {
  return nowMs >= RELEASE_UTC_MS ? 'out' : 'pre';
}
