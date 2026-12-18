// The rules of a web round, with no page in sight, so scripts/test_play.mjs can
// test them in Node. play.js draws the board and calls these.

// "{name} moved" + {name: "Japan"} -> "Japan moved". A missing value throws.
export function fill(template, values) {
  return template.replace(/\{([A-Za-z]+)\}/g, function (_m, key) {
    if (!(key in values)) throw new Error('no value for {' + key + '} in: ' + template);
    return String(values[key]);
  });
}

// A shuffled copy that is never already the right answer.
export function shuffleNotCanonical(ids, random = Math.random) {
  const arr = ids.slice();
  do {
    for (let i = arr.length - 1; i > 0; i--) {
      const j = Math.floor(random() * (i + 1));
      const tmp = arr[i];
      arr[i] = arr[j];
      arr[j] = tmp;
    }
  } while (arr.every(function (id, idx) { return id === ids[idx]; }));
  return arr;
}

// Simple scoring, as scorePositional() in the game's
// packages/sort_core/lib/src/scoring/score_positional.dart: exact places only.
export function scorePositional(playerOrder, canonicalOrder) {
  const total = canonicalOrder.length;
  let correct = 0;
  for (let i = 0; i < total; i++) {
    if (playerOrder[i] === canonicalOrder[i]) correct++;
  }
  return { percent: Math.round((correct / total) * 100), correctSlots: correct, totalSlots: total };
}

// What "Share my score" sends: the game, the question, the score and the link.
// Never a country, a value or the order. The link is the page's own address from
// the round data, not location.href, which can carry a sender's tracking id.
export function buildShareText(round, result) {
  return [
    'Sorting Geography',
    round.shareQuestion,
    fill(round.strings.shareScore, {
      percent: result.percent, correct: result.correctSlots, total: result.totalSlots,
    }),
    round.url,
  ].join('\n');
}
