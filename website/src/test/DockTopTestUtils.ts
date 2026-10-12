import { afterEach, beforeEach } from 'vitest'

// happy-dom's `top` parser drops `min(...)` and `calc(... var() ...)`, so
// `el.style.top` reads '' for the top-down dock root's real value. This wraps
// the prototype setter to record what React assigned. A browser keeps the value.
export function recordAssignedTop() {
  const proto = Object.getPrototypeOf(document.createElement('div').style) as object
  const original = Object.getOwnPropertyDescriptor(proto, 'top')!
  const seen = new Map<object, string>()
  beforeEach(() => {
    seen.clear()
    Object.defineProperty(proto, 'top', {
      ...original,
      set(this: object, value: string) {
        seen.set(this, String(value))
        original.set!.call(this, value)
      },
    })
  })
  afterEach(() => { Object.defineProperty(proto, 'top', original) })
  // undefined when React never assigned a `top` to the element.
  return (el: HTMLElement): string | undefined => seen.get(el.style)
}
