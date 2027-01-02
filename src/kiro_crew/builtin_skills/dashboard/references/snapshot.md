# Looking at the page: the details

What `dashboard_snapshot` draws, its options and how to read its answer.

**Look at the page.** `dashboard_snapshot` draws your applied page in the
same offline run as the save check, over your real data, and returns a PNG file path; open it
with your file-read tool. By default the picture is one 1280x800 view of the
top of the page, as the person's tab shows it in the default light theme, so
judge what it says as well as layout, colour, type and fit. Ask for more with
its optional arguments: `scheme: "dark"` for the default dark theme, `width: 320`
for a small phone (320 to 1600), and `full_page: true` for the whole page height.
A dark or narrow look is worth one picture when you change colours or layout;
the person's own theme pack can still show other colours. The answer also prints the rendered text of the WHOLE
page, below the first screen too, between two fixed lines: check each bound
value there, and look after a field for `[not current]` (the read had no value
for it) or `[updated <age> · ...]` / `[may be out of date · ...]` (its value is
stale), in the Dashboard's language. The
text leaves out canvas drawings and form-control values, and is cut at 6000 characters (the answer says so). A page
you only saved has no picture: apply it first. When the run cannot start it
answers "no image" with the reason and no file; an earlier picture is not the
page as it is now. A template page has no picture. The file and the text hold
real values: leave them where they are.
