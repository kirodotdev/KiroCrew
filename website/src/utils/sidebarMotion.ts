/** How the computer layout's sidebar opens and closes (`App`). What opens beside it moves the same way. A phone's drawer has its own (`useDrawerSwipe`). */
export const SIDEBAR_MS = 150
export const SIDEBAR_EASE = [0.2, 0, 0, 1] as const
/** The same, as a CSS transition's time and curve. */
export const SIDEBAR_TRANSITION = `${SIDEBAR_MS}ms cubic-bezier(${SIDEBAR_EASE.join(', ')})`
