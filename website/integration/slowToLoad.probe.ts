// A module that is still loading when the importing test's ceiling runs out: its top
// level waits on a gate that test opens only once it has timed out
// (setup.refactor.determinism.test.ts).
await (globalThis as { slowToLoadProbeGate?: Promise<void> }).slowToLoadProbeGate

export const loaded = true
