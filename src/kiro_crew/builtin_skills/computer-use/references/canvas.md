# Drawing and clicking on a canvas

Moved verbatim from the computer-use `SKILL.md` core.

## Drawing: a drag needs `steps` to be a stroke

Two things that will cost you a turn otherwise:

- **Select the tool by `element_index` first, not by clicking pixels.** A drawing
  app's pencil/brush/shape buttons are ordinary addressable controls, so
  `computer_click(app=…, element_index=…)` selects them with no pointer movement at
  all. Only the canvas itself needs coordinates.
- **A curved stroke near a window edge can be refused.** The bow travels away from
  the straight line between your two points, and every point of the path has to be
  inside the target window, so a stroke that starts and ends inside can still be
  refused if the curve would leave it. Use `path: "straight"`, or move the endpoints
  inward.

## Clicking inside a canvas: converting image pixels

When a surface has no addressable element (a canvas, a map, a chart), the screenshot
note carries the conversion you need:

```
  (800x450 jpeg, 24.2 KB, 0.500x the window's 1600x900) ... on a canvas, map or
  chart: screen_x = 200 + image_x / 0.500, screen_y = 100 + image_y / 0.500.
```

Read a position off the image, apply that, and you have a screen point for
`computer_click(x=…, y=…)` or `computer_drag`. Use it **only** when there is no
element to address: an element's own frame is exact, while this is a measurement off a
scaled image and carries its rounding. If it is absent, the window's geometry could
not be read: fall back to element frames rather than guessing a ratio.
