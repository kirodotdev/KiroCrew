// Small, browser-native keyboard guards shared by the model editor and import review.
// Neither helper changes the KiroCrew permission / model execution path.
export function isTextComposing(event) {
  const native = event?.nativeEvent || event
  return Boolean(event?.isComposing || native?.isComposing ||
    event?.keyCode === 229 || native?.keyCode === 229)
}

export function trapDialogTab(event, dialog) {
  if (!dialog || event.key !== 'Tab') return false
  const focusable = [...dialog.querySelectorAll(
    'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'
  )].filter(element => element.getAttribute('aria-hidden') !== 'true' &&
    element.getClientRects().length > 0)
  const active = dialog.ownerDocument.activeElement
  if (!focusable.length) { event.preventDefault(); dialog.focus(); return true }
  const first = focusable[0], last = focusable[focusable.length - 1]
  if (!dialog.contains(active) || (event.shiftKey && active === first) ||
      (!event.shiftKey && active === last)) {
    event.preventDefault()
    ;(event.shiftKey ? last : first).focus()
    return true
  }
  return false
}
