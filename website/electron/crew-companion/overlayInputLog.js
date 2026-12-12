/**
 * One log line per change of a companion overlay's click-through mode.
 *
 * The overlay covers a whole display and flips `setIgnoreMouseEvents` from several
 * places (create, blank, display hand-off, drag start/end, the hit-test poll). When a
 * click is lost, this record says whether the overlay was click-through at that moment
 * and which event put it there. A line carries the display id, the two argument
 * values and a cause word: never a cursor position, a window title or page content.
 *
 * The `hit_test` cause flips each time the pointer enters or leaves the sprite, so its
 * lines are limited to one per second per overlay, carrying how many changes were
 * skipped since the previous line. Every other cause is rare and always written.
 */

const HIT_TEST_LOG_INTERVAL_MS = 1000;

/**
 * @param {(line: string) => void} write where a line goes (the companion's log)
 * @param {() => number} [now] clock in ms, injectable for tests
 * @returns {(win: object, displayId: number|null, ignore: boolean, opts: object|undefined, cause: string) => void}
 */
function createOverlayInputLog(write, now = Date.now) {
  /** @type {WeakMap<object, {at: number, skipped: number}>} */
  const hitTest = new WeakMap();
  return function recordOverlayInput(win, displayId, ignore, opts, cause) {
    const forward = Boolean(opts && opts.forward);
    let line =
      `companion overlay input: display=${displayId ?? "unknown"} ` +
      `ignore=${Boolean(ignore)} forward=${forward} cause=${cause}`;
    if (cause === "hit_test") {
      const t = now();
      const last = hitTest.get(win);
      if (last && t - last.at < HIT_TEST_LOG_INTERVAL_MS) {
        last.skipped += 1;
        return;
      }
      line += ` skipped=${last ? last.skipped : 0}`;
      hitTest.set(win, { at: t, skipped: 0 });
    }
    write(line);
  };
}

module.exports = { createOverlayInputLog, HIT_TEST_LOG_INTERVAL_MS };
