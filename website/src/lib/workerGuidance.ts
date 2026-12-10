/**
 * Where worker guidance files live (`kiro_crew/worker_guidance.py`), passed into
 * the copy as values so no translation rewrites a path.
 */
export const guidanceDirs = { global: '~/.kiro/crew/workers/', project: '.kiro/crew/workers/' } as const
