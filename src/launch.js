// THE release moment (Story 18.8). This is the ONE place it is written down.
//
// Everything else reads it:
//   - src/worker.js imports it and marks every page "out" from this moment on,
//     so the same URL flips with no redeploy and no JavaScript;
//   - scripts/build_launch.py reads it and writes every date, every "comes to"
//     and "out now" line, and the countdown's data-release attribute into the
//     pages; its --check mode fails CI when any page carries the date or a
//     launch phrase it did not generate.
// Change the moment here, run `python3 scripts/build_launch.py`, commit both.
//
// 2026-12-28 (Ra'uf): both stores carry the game, so the site is "out" from
// 28 December 2026, 15:00 UTC. RELEASE_DATE_KNOWN = false would make every
// "pre" line say "Coming any day" with no date, time or countdown.
export const RELEASE_UTC_MS = 1798470000000;
export const RELEASE_DATE_KNOWN = true;

// "pre" before the moment, "out" from the moment itself onwards.
export function launchState(nowMs) {
  return nowMs >= RELEASE_UTC_MS ? 'out' : 'pre';
}
