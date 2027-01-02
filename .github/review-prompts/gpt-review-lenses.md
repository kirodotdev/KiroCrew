Work file by file. For every changed function, trace each new or changed branch with a normal input, an empty input, a repeated call and an error from each callee.
===
Work by state and time. Follow every piece of state this diff writes (files, caches, registries, config, UI state): who else reads or writes it, what happens on restart, on cancel, on two callers at once, on partial failure, and whether cleanup runs on each exit.
===
Work by contract. For every changed signature, return value, event, route, schema, setting and string, open every caller and consumer in the repository (also the ones the diff does not touch) and check that each still holds. Check each AUTOSDE rule marked blocking against the files it matches.
===
Work by promise. List what the PR description, the docs and the UI text in this diff promise, then check each promise against the code on every surface it names (each channel, each harness, each platform, first run and upgrade).
