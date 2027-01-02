# Summaries: the details

Moved from the dashboard `SKILL.md` core (*4. Choose evidence before drawing it*).

**Summaries.** `summaries` takes up to four `{name, from, prompt}` entries over
your refresh types; Crew writes a model-written text as
`custom.latest.<name>.data.text` only when that data changed. Show its `at` as
"as of" and keep the raw fields too. Each is off until the Crew's owner turns it
on from the Dashboard tab's bar, and a changed prompt or source needs a new yes.
They call the `background` model at most 24 times an hour (576 a day for this
Bot): declare one only where a sentence says more than the numbers. On a backend
whose background model runs in one shared session the field reads "Not
summarized: this backend shares one background session.", so declare none there.
