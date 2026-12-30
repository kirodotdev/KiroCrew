/**
 * Whether *el* has no box: a `display: none` on it or around it hides it.
 *
 * It then reports a size of 0, and a `ResizeObserver` says so. That is not a size
 * it is ever drawn at, so whoever sizes something else by it keeps the last real
 * size, and the page comes back the way it was.
 */
export const isHiddenBox = (el: HTMLElement): boolean => el.clientWidth === 0 && el.offsetHeight === 0
