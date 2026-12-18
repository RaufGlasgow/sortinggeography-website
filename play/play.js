// One playable round (/play/<slug>/). The page carries the round as data in
// <script type="application/json" id="round"> (scripts/build_play.py); this
// file draws it and handles drag, tap and keyboard. It stores nothing and asks
// the network for nothing but the five flags. Rules and share text: round.js.

import { buildShareText, createBoard, fill, scorePositional, shuffleNotCanonical } from './round.js';

const ROUND = JSON.parse(document.getElementById("round").textContent);
const S = ROUND.strings;

const DRAG_ICON =
  '<svg class="drag-ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">' +
  '<line x1="5" y1="9" x2="19" y2="9"/>' +
  '<line x1="5" y1="15" x2="19" y2="15"/>' +
  '</svg>';

const CHECK_ICON =
  '<svg class="verdict-ic" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<polyline points="2.2 6.3 4.8 9 9.8 3.2"/>' +
  '</svg>';

const CROSS_ICON =
  '<svg class="verdict-ic" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" aria-hidden="true">' +
  '<line x1="3" y1="3" x2="9" y2="9"/>' +
  '<line x1="9" y1="3" x2="3" y2="9"/>' +
  '</svg>';

const countryById = Object.create(null);
const flagById = Object.create(null);
ROUND.countries.forEach(function (c) {
  countryById[c.id] = c;
  /* One <img> per country, moved from row to row, so a flag never reloads. */
  const img = document.createElement("img");
  img.className = "flag-svg";
  img.src = c.flag;
  img.alt = "";
  img.width = 34;
  img.height = 24;
  img.draggable = false;
  flagById[c.id] = img;
});

/* One value too wide for its column: all five go down a size, so they match. */
const longValues = ROUND.countries.some(function (c) { return c.label.length > 10; });

const canonicalIds = ROUND.countries.map(function (c) { return c.id; });

/* DOM refs */
const stageEl = document.getElementById("stage");
const listEl = document.getElementById("band-list");
const cueEl = document.getElementById("q-cue");
const playActionsEl = document.getElementById("play-actions");
const checkBtn = document.getElementById("check-btn");
const resultPanelEl = document.getElementById("result-panel");
const scoreHeadingEl = document.getElementById("score-heading");
const scorePctEl = document.getElementById("score-pct");
const scoreDerivEl = document.getElementById("score-derivation");
const shareBtn = document.getElementById("share-btn");
const shareLabelEl = document.getElementById("share-label");
const srLiveEl = document.getElementById("sr-live");

/* Game state */
const board = createBoard(shuffleNotCanonical(canonicalIds));
let revealed = false;
let lastResult = null;
let committedPosById = Object.create(null);
let dragState = null;
let suppressNextClick = false;

function prefersReducedMotion() {
  return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function announce(msg) {
  srLiveEl.textContent = "";
  window.requestAnimationFrame(function () {
    srLiveEl.textContent = msg;
  });
}

/* Says what board reported, and only that. */
function announceResult(result) {
  if (!result) return;
  const name = countryById[result.id].name;
  if (result.did === "picked") announce(fill(S.srSelected, { name: name, position: result.position }));
  else if (result.did === "moved") announce(fill(S.srMoved, { name: name, position: result.position, total: canonicalIds.length }));
  else announce(S.srCancelled);
}

function captureTops() {
  const tops = Object.create(null);
  const buttons = listEl.querySelectorAll(".band");
  for (let i = 0; i < buttons.length; i++) {
    const btn = buttons[i];
    tops[btn.dataset.id] = btn.getBoundingClientRect().top;
  }
  return tops;
}

function animateFlip(beforeTops, staggerBottomUp) {
  if (prefersReducedMotion()) return;
  const buttons = listEl.querySelectorAll(".band");
  const count = buttons.length;
  const movedButtons = [];

  for (let i = 0; i < count; i++) {
    const btn = buttons[i];
    const id = btn.dataset.id;
    if (!(id in beforeTops)) continue;
    const afterTop = btn.getBoundingClientRect().top;
    const deltaY = beforeTops[id] - afterTop;
    if (Math.abs(deltaY) > 0.5) {
      btn.style.transition = "none";
      btn.style.transform = "translate3d(0, " + deltaY + "px, 0)";
      movedButtons.push({ btn: btn, index: i });
    }
  }

  if (movedButtons.length === 0) return;
  void listEl.offsetHeight;

  movedButtons.forEach(function (entry) {
    const delay = staggerBottomUp ? (count - 1 - entry.index) * 32 : 0;
    const dur = staggerBottomUp ? 380 : 210;
    entry.btn.style.transition = "transform " + dur + "ms cubic-bezier(0.22, 1, 0.36, 1) " + delay + "ms";
    entry.btn.style.transform = "translate3d(0, 0, 0)";
    window.setTimeout(function () {
      entry.btn.style.transition = "";
      entry.btn.style.transform = "";
    }, dur + delay + 40);
  });
}

function updateCueText() {
  if (revealed) {
    cueEl.textContent = S.cueRevealed;
    return;
  }
  const picked = board.picked();
  if (picked) {
    cueEl.textContent = fill(board.hasMoved() ? S.cueMoved : S.cueSelected, { name: countryById[picked].name });
  } else {
    cueEl.textContent = S.cue;
  }
}

function renderBoard(focusId) {
  const idsToRender = revealed ? canonicalIds : board.order();
  const picked = board.picked();
  const total = idsToRender.length;
  const frag = document.createDocumentFragment();

  idsToRender.forEach(function (id, idx) {
    const c = countryById[id];
    const pos = idx + 1;
    const li = document.createElement("li");
    li.className = "band-item";

    const el = document.createElement(revealed ? "div" : "button");
    if (!revealed) el.type = "button";
    el.className = "band";
    el.dataset.id = id;
    el.dataset.index = String(idx);

    let placedCorrectly = false;
    let playerPos = pos;

    if (revealed) {
      playerPos = committedPosById[id];
      placedCorrectly = (playerPos === pos);
      el.classList.add("is-revealed", placedCorrectly ? "is-correct" : "is-missed");
    } else {
      const isSelected = picked === id;
      if (isSelected) {
        el.classList.add("is-selected");
        el.setAttribute("aria-pressed", "true");
        el.setAttribute("aria-label", fill(S.rowSelected, { position: pos, total: total, name: c.name }));
      } else {
        el.setAttribute("aria-pressed", "false");
        if (picked) {
          el.classList.add("is-target-hint");
          el.setAttribute("aria-label", fill(S.rowTarget,
            { position: pos, total: total, name: c.name, selected: countryById[picked].name }));
        } else {
          el.setAttribute("aria-label", fill(S.rowIdle, { position: pos, total: total, name: c.name }));
        }
      }
    }

    const badgeHtml = revealed
      ? '<span class="verdict-badge" aria-hidden="true"><span class="verdict-dot ' +
        (placedCorrectly ? "ok" : "miss") + '">' +
        (placedCorrectly ? CHECK_ICON : CROSS_ICON) +
        "</span></span>"
      : "";

    /* Names, values and strings go in as text, never as HTML. */
    el.innerHTML =
      '<span class="slot-num" aria-hidden="true">' + pos + "</span>" +
      '<span class="flag-wrap">' + badgeHtml + "</span>" +
      '<span class="name-col"><span class="country-name"></span></span>' +
      '<span class="trailing">' + (revealed ? '<span class="value-txt"></span>' : DRAG_ICON) + "</span>";
    el.querySelector(".flag-wrap").prepend(flagById[id]);
    el.querySelector(".country-name").textContent = c.name;
    if (revealed) {
      const valueEl = el.querySelector(".value-txt");
      valueEl.textContent = c.label;
      valueEl.classList.toggle("is-long", longValues);
      if (!placedCorrectly) {
        const note = document.createElement("span");
        note.className = "placed-note";
        note.textContent = fill(S.placedNote, { position: playerPos });
        el.querySelector(".name-col").appendChild(note);
      }
      /* A <div> has no role, so an aria-label on it is ignored. The row's words
         are real text instead, and what they describe is hidden from readers. */
      Array.prototype.forEach.call(el.children, function (part) { part.setAttribute("aria-hidden", "true"); });
      const words = document.createElement("span");
      words.className = "sr-only";
      words.textContent = fill(placedCorrectly ? S.rowRight : S.rowWrong,
        { position: pos, total: total, name: c.name, value: c.label, placed: playerPos });
      el.appendChild(words);
    }

    if (!revealed) {
      el.addEventListener("pointerdown", onBandPointerDown);
      el.addEventListener("click", onBandClick);
      el.addEventListener("keydown", onBandKeyDown);
    }

    li.appendChild(el);
    frag.appendChild(li);
  });

  listEl.innerHTML = "";
  listEl.appendChild(frag);
  updateCueText();

  if (focusId) {
    const targetBtn = listEl.querySelector('.band[data-id="' + focusId + '"]');
    if (targetBtn) targetBtn.focus();
  }
}

/* ---- Pointer drag (touch + mouse) ------------------------------------ */
function onBandPointerDown(e) {
  if (revealed) return;
  const id = e.currentTarget.dataset.id;
  finishDrag(false); /* a second finger or pointer ends the drag before it */
  if (!e.isPrimary) return;
  if (e.pointerType === "mouse" && e.button !== 0) return;

  /* Looked up again: ending the drag before may have redrawn the rows. */
  const btn = listEl.querySelector('.band[data-id="' + id + '"]');
  const startIndex = Number(btn.dataset.index);
  const buttons = Array.prototype.slice.call(listEl.querySelectorAll(".band"));
  const rects = buttons.map(function (b) { return b.getBoundingClientRect(); });
  const pitch = rects.length > 1 ? (rects[1].top - rects[0].top) : (rects[0].height + 7);

  dragState = {
    pointerId: e.pointerId,
    id: id,
    btn: btn,
    buttons: buttons,
    startIndex: startIndex,
    targetIndex: startIndex,
    startX: e.clientX,
    startY: e.clientY,
    pitch: pitch,
    active: false
  };

  window.addEventListener("pointermove", onWindowPointerMove);
  window.addEventListener("pointerup", onWindowPointerUp);
  window.addEventListener("pointercancel", onWindowPointerCancel);
  window.addEventListener("blur", abandonDrag);
  btn.addEventListener("lostpointercapture", abandonDrag);
}

function onWindowPointerMove(e) {
  if (!dragState || e.pointerId !== dragState.pointerId) return;
  const dx = e.clientX - dragState.startX;
  const dy = e.clientY - dragState.startY;

  if (!dragState.active) {
    if (Math.hypot(dx, dy) < 6) return;
    dragState.active = true;
    board.release();
    updateCueText();
    dragState.buttons.forEach(function (b) {
      b.classList.remove("is-selected", "is-target-hint");
    });
    dragState.btn.classList.add("is-dragging");
    try { dragState.btn.setPointerCapture(dragState.pointerId); } catch (_) {}
  }

  e.preventDefault();
  const minDy = -dragState.startIndex * dragState.pitch;
  const maxDy = (dragState.buttons.length - 1 - dragState.startIndex) * dragState.pitch;
  const clampedDy = Math.max(minDy - 12, Math.min(maxDy + 12, dy));
  dragState.btn.style.transform = "translate3d(0, " + clampedDy + "px, 0) scale(1.015)";

  const offsetSlots = Math.round(dy / dragState.pitch);
  const nextTarget = Math.max(0, Math.min(dragState.buttons.length - 1, dragState.startIndex + offsetSlots));

  if (nextTarget !== dragState.targetIndex) {
    dragState.targetIndex = nextTarget;
    applyDragSiblingShifts();
  }
}

function applyDragSiblingShifts() {
  if (!dragState) return;
  const from = dragState.startIndex;
  const to = dragState.targetIndex;
  const pitch = dragState.pitch;

  dragState.buttons.forEach(function (b, idx) {
    if (idx === from) return;
    if (from < to && idx > from && idx <= to) {
      b.style.transform = "translate3d(0, " + (-pitch) + "px, 0)";
    } else if (from > to && idx >= to && idx < from) {
      b.style.transform = "translate3d(0, " + pitch + "px, 0)";
    } else {
      b.style.transform = "translate3d(0, 0, 0)";
    }
  });
}

/* Every way a drag ends comes through here: let go (commit), or cancelled by the
   system, lost capture, the window losing focus, a second pointer, Escape, or
   "Check my order" (no commit: the row goes back). */
function finishDrag(commit) {
  if (!dragState) return;
  const state = dragState;
  dragState = null;

  window.removeEventListener("pointermove", onWindowPointerMove);
  window.removeEventListener("pointerup", onWindowPointerUp);
  window.removeEventListener("pointercancel", onWindowPointerCancel);
  window.removeEventListener("blur", abandonDrag);
  state.btn.removeEventListener("lostpointercapture", abandonDrag);

  if (!state.active) return;

  suppressNextClick = true;
  window.setTimeout(function () { suppressNextClick = false; }, 0);

  try { state.btn.releasePointerCapture(state.pointerId); } catch (_) {}

  const result = commit ? board.drop(state.id, state.targetIndex) : null;
  renderBoard(state.id);
  announceResult(result);
}

function abandonDrag() {
  finishDrag(false);
}

function onWindowPointerUp(e) {
  if (!dragState || e.pointerId !== dragState.pointerId) return;
  finishDrag(true);
}

function onWindowPointerCancel(e) {
  if (!dragState || e.pointerId !== dragState.pointerId) return;
  finishDrag(false);
}

/* ---- Tap-to-move (and Enter/Space activation) ------------------------ */
function onBandClick(e) {
  if (revealed) return;
  if (suppressNextClick) return;

  finishDrag(false); /* Enter or Space while the mouse still holds a row */
  const beforeTops = captureTops();
  const result = board.activate(e.currentTarget.dataset.id);
  renderBoard(result.id);
  animateFlip(beforeTops, false);
  announceResult(result);
}

/* ---- Keyboard reorder ------------------------------------------------ */
function onBandKeyDown(e) {
  if (revealed) return;
  if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
  e.preventDefault();
  finishDrag(false);
  const id = e.currentTarget.dataset.id;
  const delta = e.key === "ArrowUp" ? -1 : 1;

  if (board.picked() === id) {
    const beforeTops = captureTops();
    const result = board.nudge(delta);
    if (!result) return;
    renderBoard(id);
    animateFlip(beforeTops, false);
    announceResult(result);
  } else {
    const focusIdx = Math.max(0, Math.min(canonicalIds.length - 1, board.order().indexOf(id) + delta));
    const nextBtn = listEl.querySelector('.band[data-index="' + focusIdx + '"]');
    if (nextBtn) nextBtn.focus();
  }
}

/* Escape works wherever the focus is, also on "Check my order". */
document.addEventListener("keydown", function (e) {
  if (e.key !== "Escape" || revealed) return;
  const wasDragging = dragState !== null && dragState.active;
  finishDrag(false);
  if (wasDragging) {
    announce(S.srCancelled);
    return;
  }
  const focusInList = listEl.contains(document.activeElement);
  const beforeTops = captureTops();
  const result = board.cancel();
  if (!result) return;
  e.preventDefault();
  renderBoard(focusInList ? result.id : null);
  animateFlip(beforeTops, false);
  announceResult(result);
});

/* ---- Check my order (in-place reveal) -------------------------------- */
checkBtn.addEventListener("click", function () {
  if (revealed) return;

  finishDrag(false);
  const beforeTops = captureTops();
  board.release();
  const order = board.order();
  committedPosById = Object.create(null);
  order.forEach(function (id, idx) {
    committedPosById[id] = idx + 1;
  });

  lastResult = scorePositional(order, canonicalIds);
  revealed = true;

  stageEl.classList.add("is-revealed");
  playActionsEl.hidden = true;
  resultPanelEl.hidden = false;

  scorePctEl.textContent = lastResult.percent + "%";
  scoreDerivEl.textContent = fill(S.scoreLine, { correct: lastResult.correctSlots, total: lastResult.totalSlots });

  listEl.setAttribute("aria-label", S.listLabelRevealed);
  renderBoard(null);
  animateFlip(beforeTops, true);

  scoreHeadingEl.focus({ preventScroll: true });
  announce(fill(S.srScore,
    { percent: lastResult.percent, correct: lastResult.correctSlots, total: lastResult.totalSlots }));
});

/* ---- Share my score (spoiler-free, see buildShareText) ---------------- */
function flashShareCopied() {
  shareLabelEl.textContent = S.shareCopied;
  announce(S.srCopied);
  window.setTimeout(function () {
    shareLabelEl.textContent = S.shareButton;
  }, 2200);
}

function copyFallback(text) {
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.left = "-9999px";
  document.body.appendChild(ta);
  ta.select();
  let copied = false;
  try { copied = document.execCommand("copy"); } catch (_) {}
  document.body.removeChild(ta);
  if (copied) flashShareCopied();
}

shareBtn.addEventListener("click", function () {
  if (!lastResult) return;
  const text = buildShareText(ROUND, lastResult);

  if (navigator.share) {
    navigator.share({
      title: "Sorting Geography",
      text: text
    }).catch(function (err) {
      if (err && err.name === "AbortError") return;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(flashShareCopied, function () { copyFallback(text); });
      } else {
        copyFallback(text);
      }
    });
    return;
  }

  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(flashShareCopied, function () { copyFallback(text); });
  } else {
    copyFallback(text);
  }
});

/* Initial render */
renderBoard(null);
