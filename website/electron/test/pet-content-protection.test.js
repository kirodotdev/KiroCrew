"use strict";

// The desktop pets' screen-capture setting: on until the user turns it off, and
// every value is handed to the overlays, the stored one included.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { PET_CONTENT_PROTECTION_KEY, createPetContentProtection } = require("../pet-content-protection");

function fakeStore(values = {}) {
  const writes = [];
  return {
    writes,
    get: (key) => values[key],
    set: (key, value) => {
      values[key] = value;
      writes.push([key, value]);
    },
  };
}

test("only a stored false turns protection off, and the stored choice is applied at creation", () => {
  for (const [stored, expected] of [[undefined, true], [true, true], ["false", true], [0, true], [false, false]]) {
    const applied = [];
    const store = fakeStore({ [PET_CONTENT_PROTECTION_KEY]: stored });
    const setting = createPetContentProtection({ store, apply: (on) => applied.push(on), log: () => {} });
    assert.equal(setting.get(), expected, `stored ${String(stored)}`);
    assert.deepEqual(applied, [expected], `stored ${String(stored)}`);
    assert.deepEqual(store.writes, []);
  }
});

test("a change is stored and applied", () => {
  const applied = [];
  const store = fakeStore();
  const setting = createPetContentProtection({ store, apply: (on) => applied.push(on), log: () => {} });
  assert.equal(setting.set(false), false);
  assert.equal(setting.get(), false);
  assert.equal(setting.set(true), true);
  assert.equal(setting.get(), true);
  assert.deepEqual(applied, [true, false, true]);
  assert.deepEqual(store.writes, [[PET_CONTENT_PROTECTION_KEY, false], [PET_CONTENT_PROTECTION_KEY, true]]);
});
