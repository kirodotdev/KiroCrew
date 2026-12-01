/**
 * One owner for the memory graph's camera: the tab's own gestures.
 *
 * cosmos.gl keeps a d3-zoom behaviour on its canvas even with `enableZoom:
 * false`. That flag only drops wheel, double-click and multi-touch input, so a
 * one-finger touch (WebKit sends touch events beside the pointer events the tab
 * listens to) or a mouse press over a point still starts a d3-zoom pan. d3-zoom
 * pans from the transform it keeps on the canvas, which `setViewTransform`
 * never updates, so every move writes zoom 1 and an offset from the origin over
 * the view the tab set: the dots leave the screen while the labels, placed from
 * the tab's view, stay. The view comes back only when the tab next writes it.
 *
 * shortcut: reaches cosmos.gl's private `zoomInstance`; the pin test in
 * memoryGraphCosmosZoom.test.ts fails on an upgrade that renames it.
 */
type ZoomOwner = { zoomInstance?: { behavior?: { filter?: (accept: () => boolean) => unknown } } }

/** Make the canvas's own d3-zoom start no gesture; programmatic transforms still apply. */
export function silenceCosmosZoom(graph: object): void {
  const behavior = (graph as ZoomOwner).zoomInstance?.behavior
  if (typeof behavior?.filter === 'function') behavior.filter(() => false)
}
