/**
 * Marks iOS on <html> (`data-side-inset-rail`), so design-tokens.css reads a
 * one-sided side inset as a status rail in landscape too. iPadOS asks for the
 * desktop page and reports itself as a Mac, so a Mac with touch counts.
 * website/docs/narrow-viewport.md.
 */
export function isIosWebKit(nav: Pick<Navigator, 'userAgent' | 'platform' | 'maxTouchPoints'> = navigator): boolean {
  if (/iPhone|iPad|iPod/.test(nav.userAgent)) return true
  return nav.platform === 'MacIntel' && nav.maxTouchPoints > 1
}

export function markSideInsetRail(root: HTMLElement = document.documentElement): void {
  if (isIosWebKit()) root.setAttribute('data-side-inset-rail', '')
}
