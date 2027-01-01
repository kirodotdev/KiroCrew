# Learning and memory commands

Moved verbatim from the kirocrew-commands `SKILL.md` core.

## Learning & Memory

| Command | Description |
|---------|-------------|
| `kirocrew learn list` | List all saved lessons |
| `kirocrew learn add "rule text"` | Save a lesson (category: knowledge); a rule of `-` reads it from a piped stdin |
| `kirocrew learn add "rule text" --category tool` | Save with category (tool/preference/knowledge) |
| `kirocrew learn add "rule text" --negative "X"` | Save with the thing to avoid |
| `kirocrew learn add "rule text" --applies on_topic` | Save as a past finding loaded only when relevant (`always`: a standing rule for every session) |
| `kirocrew learn remove "query"` | Remove lessons matching substring (add `--repo-scope FRAG` to remove only that scope, `--repo-scope=` for global only) |
| `kirocrew memory list` | Show semantic memory entries |
| `kirocrew memory search "query"` | Search episodic memories |
| `kirocrew memory stats` | Show memory statistics |
| `kirocrew memory audit` | Scan memory for suspicious content |
| `kirocrew memory create-store <name>` | Create the directory of a named V1 store declared in `memory_stores` (`use` never creates it; refuses the default store, an undeclared name and a V2 member store) |
| `kirocrew memory export` | Export the default store's rows to JSON (stdout) |
| `kirocrew memory export -o file.json` | Export to file |
| `kirocrew memory export --store <name>` | Export a named store's rows instead |
| `kirocrew memory import file.json` | Import from JSON |
| `kirocrew memory import --store <name> file.json` | Import into a named store instead |
| `kirocrew memory import-text notes.md` | Offer the facts in a text or Markdown file and save the ones you confirm |
| `kirocrew memory import-text --store <name> notes.md` | Offer and save them into a named store instead |
| `kirocrew memory migrate` | Migrate legacy markdown memory to vector store |
| `kirocrew memory backup [--keep N] [--store <name>]` | Back up active stores now |
| `kirocrew memory backups [--store <name>]` | List backups, newest first |
| `kirocrew memory restore [--store <name>] [--from FILE \| --cancel-pending \| --merge-from DB [--apply]]` | Restore a store from a backup (default: its newest); `--merge-from` adds back only missing rows, dry run unless `--apply` |
| `kirocrew memory carve --store <name>` | Filter or count a crew store's memory by carve facets (`--scope`, `--surface`, `--crew`, `--session-key`) |
| `kirocrew memory retired [--restore ID]` | List episodes a semantic write superseded, and restore one |
| `kirocrew memory forget KEY` | Delete one semantic memory key after you confirm it (owner only; needs a terminal and the running gateway; not on native Windows). `--superseded-by KEY` records the live key that replaces it |
| `kirocrew memory forget --file PATH` | Delete every key the file lists (one per line) after one confirmation where you type the count; a key changed since it was shown is kept. Owner-only |
| `kirocrew memory show [preferences\|projects\|history]` | Show the markdown memory layer (default: all three; `--format md\|json`, `--since YYYY-MM-DD` for history) |
| `kirocrew memory dream list` | Print the Dreaming approval list (read-only) |
| `kirocrew memory dream run` | Ask the gateway for a Dreaming run now |
| `kirocrew memory dream label` | Mark sampled proposals agree/disagree; `--report` for precision |
| `kirocrew memory shadow report` | Per shadow memory stage, show its flag, window, days, sessions and would-change rate, read-only (`--stage`, `--since YYYY-MM-DD` or `<n>d`, `--store`, `--json`) |
| `kirocrew memory shown` | Lessons no recorded prompt carried, read-only (`--since`, `--store`, `--limit`, `--json`) |
| `kirocrew knowledge stats` | Count sources, documents and items in the knowledge library (read-only; `--json` for JSON) |
| `kirocrew knowledge dedup` | Preview cross-source duplicate knowledge documents (dry-run) |
| `kirocrew knowledge dedup --apply` | Actually collapse the duplicates |
| `kirocrew consolidate` | List sessions with unconsolidated messages |
| `kirocrew consolidate SESSION_KEY` | Force consolidate a session (triggers auto-skill extraction) |
| `kirocrew consolidate --all` | Consolidate all pending sessions |
