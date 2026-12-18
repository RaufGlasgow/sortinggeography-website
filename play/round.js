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

// The order on the board, and the country that is picked up. Every change goes
// through here and answers with what really happened: {did, id, position}, did
// being 'picked', 'moved' or 'cancelled', or null when nothing did. The page
// announces only that answer, so its words cannot differ from the board.
export function createBoard(start) {
  let order = start.slice();
  let picked = null;
  let before = null; // the order when it was picked up, for cancel()

  function result(did, id) {
    return { did: did, id: id, position: order.indexOf(id) + 1 };
  }
  function put(id, idx) {
    const next = order.filter(function (other) { return other !== id; });
    next.splice(idx, 0, id);
    order = next;
  }
  function hasMoved() {
    return picked !== null && order.join() !== before.join();
  }
  function release() {
    picked = null;
    before = null;
  }

  return {
    order: function () { return order.slice(); },
    picked: function () { return picked; },
    hasMoved: hasMoved,
    release: release,
    // A tap, click, Enter or Space on a row.
    activate: function (id) {
      if (picked === null) {
        picked = id;
        before = order.slice();
        return result('picked', id);
      }
      const moving = picked;
      const kept = hasMoved();
      if (moving !== id) put(moving, order.indexOf(id));
      release();
      return result(moving !== id || kept ? 'moved' : 'cancelled', moving);
    },
    // An arrow key on the picked-up row.
    nudge: function (delta) {
      const to = order.indexOf(picked) + delta;
      if (picked === null || to < 0 || to >= order.length) return null;
      put(picked, to);
      return result('moved', picked);
    },
    // A finished drag.
    drop: function (id, idx) {
      release();
      if (order.indexOf(id) === idx) return null;
      put(id, idx);
      return result('moved', id);
    },
    // Escape: everything back to where it was when picked up.
    cancel: function () {
      if (picked === null) return null;
      const id = picked;
      order = before;
      release();
      return result('cancelled', id);
    },
  };
}
