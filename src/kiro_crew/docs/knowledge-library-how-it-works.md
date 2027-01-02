# Knowledge Library

Semantic search over your own documents, folders, and generated artifacts. Add a
file and its text is chunked, indexed, and searchable by meaning rather than by
exact wording, with every result citing the source it came from.

## What gets indexed

Uploaded documents and synced folders are indexed when you add them. Two more
sources are opt-in, both off by default: saved artifacts, with
`knowledge.auto_ingest_artifacts` (kinds from `knowledge.auto_ingest_artifact_kinds`,
default markdown, text, html and json), and documents the agent reads during its
work, which go to the Global library with `knowledge.auto_add_documents`. That
switch does not cover a bot's own library: a bot can add documents there even
when it is off. Text is split into overlapping chunks so a match can be quoted
in context, and entities and relations found in each chunk are linked into a
graph that connects passages across different files.

You can also ask the agent to find web sources on a topic. The built-in
`find-sources` skill lists at most ten pages and adds only the ones you pick,
each after reading it in full. Adding to the Global library needs
`knowledge.auto_add_documents`; a bot with its own library adds the pages there
whether the switch is on or off.

A very long document can be cut: only its start is stored, and its end is not
searchable. The Knowledge page marks such a source "Partly indexed" and, when it
can, names the last searchable line. A cut inside the first line reads "only the start
is searchable". A source with several documents shows how many are partly indexed; a
folder source lists the line on each file's row. To cover the end, add it as separate
smaller documents.

A single web page can be added too: Add Source, then Web Page, then paste an
`https://` link. Kiro Crew fetches it once itself, with no agent involved, and stores
the text, with the link and the fetch time on the source row; Sync fetches it
again. Only hosts listed in `knowledge.doc_ingest_hosts` are fetched, and that list
is empty by default, so nothing is fetched until you add a host, for example
`kirocrew config set knowledge.doc_ingest_hosts '["example.com"]'`. A host matches
exactly: `example.com` does not cover `docs.example.com`.

## Who can read a source

Each source is for **Global (every bot)** or for one bot alone. A bot reads Global
plus its own sources, and your own dashboard reads everything. An app's own token
reads Global only. A bot session an app starts reads like that bot (Global plus
the bot's own sources) unless the app's grant sets memory to none; then it reads
Global only. Every source made before this choice existed is Global.

- **Add Source** has an **Available to** choice. It starts from the page's **Bot**
  picker each time you open the form; after that only you change it. A Bedrock
  knowledge base source is always Global.
- The **Bot** picker (**All sources**, **Global only**, or one bot) filters what the
  page shows. It appears only on the **List View** and **Sources** tabs. A card for
  one bot's source reads "Only for bot <name>".
- A document a bot adds with `knowledge_add_document` goes to that bot's own
  Auto-added source, not to Global.
- `knowledge_list_sources` marks a bot's own sources `[this bot only]`, and
  `knowledge_remove_source` removes one of them when the user asks. A bot can remove
  only its own sources. An app's session may add or remove documents only when its
  grant's memory setting is read and write.
- A bot's own Memory page shows a **Knowledge for this bot** line counting its own
  sources, once the source list loads; a click opens the Knowledge page with that
  bot picked. A shared memory store's page has no such line.

This keeps one bot's documents out of the others' answers. It is not a wall
against a bot's own shell: the library file stays readable in the sandbox.

## What search returns

A ranked list of passages, each with a citation naming where it came from:
`**Source:**` for a document, `**File:**` for a file inside a synced folder,
`**Artifact:**` for something you saved, and `**Link:**` for a URL. Results
combine keyword and meaning-based matching, so an exact phrase and a paraphrase
both find the passage.

## Duplicates

Near-identical passages from different sources are collapsed to one result, so
uploading the same document twice — directly and through a folder sync — does not
double every hit.

## Removing documents

A file panel offers a Remove toggle (green book icon, and a "Remove from
Knowledge Library" row in the ⋯ menu) only for a document the panel itself
added, as its own per-file source. A file that is in the library through a
synced folder shows the green badge without a Remove action; remove it from the
Knowledge page instead. Removing deletes that file's source and all of the
chunks and graph entities indexed from it; the file itself stays on disk. The
panel then offers Add again, unless another source still covers the file.

The Knowledge page removes sources at larger granularity: the Knowledge
Detail view deletes a single item, and the Knowledge page supports bulk
deletion of a selection.

Deletion is permanent. There is no undo, and it cascades to everything
derived from the removed sources — indexed chunks, extracted graph entities
and their search contributions are all dropped with the source.

## Three levels of quality

Search runs three legs and fuses whatever they return, so it degrades in a defined
order rather than failing:

1. **Full** — the embedding model is loaded, so meaning-based, keyword and graph
   matching all contribute to the ranking.
2. **Keyword and graph** — no embedding model, so results come from full-text and
   graph matching. Exact wording still works; paraphrases are weaker.
3. **Keyword only** — the graph leg finds no entity matching your terms, so
   full-text matching answers alone. Keyword search is a local index with no model
   behind it, so it is always available.

When the embedding model is unavailable, the agent's search result says so: its
header, or its "No relevant knowledge found." answer, notes that only keyword
results were used.

## Settings

`knowledge.auto_ingest_artifacts` (default `false`) indexes saved artifacts and
keeps them in sync; `knowledge.auto_add_documents` (default `false`) lets the
agent add documents it reads to the Global library. That switch does not cover a
bot's own library: a bot can add documents there even when it is off.
`knowledge.extraction_pool_size` sets how many model workers extract entities at
once (default 3, 1–10; the workers are released after five idle minutes, and a
new size applies the next time the pool starts from idle). The embedding model can be
pointed elsewhere with `KIROCREW_EMBED_MODEL_URL` or `KIROCREW_EMBED_MODEL_PATH`.

For how the graph itself is built and stored, see the contributor spec
`docs/system-specs/modules/knowledge.md`.
