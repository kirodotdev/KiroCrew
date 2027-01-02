/**
 * Where worker guidance files live (`kiro_crew/worker_guidance.py`), passed into
 * the copy as values so no translation rewrites a path.
 */
export const guidanceDirs = { global: '~/.kiro/crew/workers/', project: '.kiro/crew/workers/' } as const

/** Where conductor.md lives (`worker_guidance.rules_files`): the layer roots, one level above `guidanceDirs`. */
export const rulesDirs = { rulesGlobal: '~/.kiro/crew/', rulesProject: '.kiro/crew/' } as const

/** The user doc on conductor.md and the workers/ folder, linked from the worker guidance popover. */
export const WORKER_GUIDANCE_DOC = 'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/conductor-rules-and-worker-guidance.md'
