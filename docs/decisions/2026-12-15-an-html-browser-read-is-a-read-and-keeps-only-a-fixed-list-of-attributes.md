# An HTML browser read is a read and keeps only a fixed list of attributes

Summary: The `browser` tool's `read` with `format: "html"` is a read (a read grant covers it, no card) and returns one document's structure only: every text node that is not empty becomes a single `…` (`format: "text"` gives the words), and an element keeps only attributes on fixed exact-name lists: structural ones and URL attributes rebuilt by the browser's URL parser to scheme, host and path (the read's own address and a popup notice's too, with no page title); every attribute but `alt` that holds label or hint text, a value, or which item is checked, selected, pressed or active (`title`, `placeholder`, `label`, `aria-label` and the like), every other attribute (`data-*`, `style`, `on*`, `srcset`, `value`, `meta` content) and every value the serializer would escape is dropped, and the kept free text (`alt`, `aria-roledescription`, `aria-keyshortcuts`) gets the gateway's redaction only.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15 (structure only: 2026-12-22)

## Decision

The `browser` tool's `read` with `format: "html"` is a read like
`format: "text"`: a read grant covers it and it draws no card. It returns the
page's structure only, and no text of the page reaches the model: in the copy,
before it leaves the page, every text node that is not empty becomes a single
`…`. An agent that wants the words uses `format: "text"`.

An element keeps only the attributes whose full lowercased name is on fixed
lists, never a pattern: structural ones (`id`, `class`, `role`, `alt` and the
like); and the URL attributes `href`, `src`, `action`, `formaction`, `poster`,
`cite` and `xlink:href`, rebuilt by the browser's own URL parser to their
scheme, host and path. The read's own address is cut the same way, a popup
notice on an html read keeps only such an address, and no page title is
sent. Apart from `alt`, an attribute that holds label or
hint text, a value, or which item is checked, selected, pressed or active
(`title`, `placeholder`, `label`, `aria-label` and the like) is not on the
list. No `srcset`, no `meta` content and no input `value` is kept, and neither
is a kept value that the serializer would escape (a `class` token that holds
such a character goes, and the rest of the `class` stays). Every other
attribute, `data-*`, `style` and `on*` handlers included, is dropped. Comments
and processing instructions go, and `script`, `style` and `template` content
and `srcdoc` are emptied. What a person typed or pasted into a secret-named
editable field is left out whole, judged on the live page by the walker's
existing check, and no new pattern decides what counts as secret. The pull
request that carries this decision keeps fewer attributes than the first issue
comment allows.

The floor, stated with the decision: the kept free text in attributes (`alt`,
`aria-roledescription` and `aria-keyshortcuts`) gets only the gateway's credential and exfiltration-URL redaction, which runs
over the whole result as it does over page text under a read grant.

## Why

An HTML read runs none of the page's scripts and gets the same redaction and
fence as a text read, and a fixed attribute list ends the search for one more
URL spelling in attributes that are not URLs, which is what had parked the
first pull request for this read. Leaving every text out ends the search for
one more way a page can hide its words from the read's checks: the issue asks
for the page's structure (link targets, image URLs, ids, classes), and the
text read already gives the words.

## Evidence

- Maintainer decision on the issue: https://github.com/kirodotdev/KiroCrew/issues/43208#issuecomment-7733730154
- Maintainer decision, structure only: https://github.com/kirodotdev/KiroCrew/issues/43208#issuecomment-7971754815
- Issue: https://github.com/kirodotdev/KiroCrew/issues/43208
- The pull request this builds on: https://github.com/kirodotdev/KiroCrew/pull/44652
