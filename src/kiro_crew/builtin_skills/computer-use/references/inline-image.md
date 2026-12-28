# Asking for the screenshot as an image

`computer_get_state(app=…, inline=True)` returns the screenshot as an image in the
same reply as the tree, when Kiro Crew can show this session's model an image. Ask
for it only when the outline cannot answer the question: the image adds the same
1,000 to 2,000 tokens to every later request as reading the file, without the extra
request.

- `inline=True` takes a screenshot the way `screenshot=True` does. Never pass it with
  `screenshot=False`: the call is refused.
- The image is the frame the `Screenshot:` line describes, so that line's size, scale
  and canvas conversion apply to it.
- When the reply ends ``Warning: `inline` left out: <reason>``, no image came (always
  on Windows and Linux). If the reply names a screenshot path and you still need the
  pixels, read it with the file-read tool, and do not ask with `inline=True` again for
  the same reason.
- Both lines are in `references/refusals.md`.
