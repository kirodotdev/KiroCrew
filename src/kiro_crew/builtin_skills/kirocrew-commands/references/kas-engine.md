# Kiro Crew's own engine (KAS) commands

Moved verbatim from the kirocrew-commands `SKILL.md` core.

## Kiro Crew's Own Engine (KAS)

Signs in and runs without kiro-cli: `kas` installs Kiro Crew's own engine bundle and holds its own Kiro identity in the vault.

| Command | Description |
|---------|-------------|
| `kirocrew kas install` | Download this release's pinned KAS engine and Node runtime (`--force` replaces an installed copy; `--from DIR` installs offline; `--version`/`--url` need `--unpinned` to leave the pin) |
| `kirocrew kas status` | Show the pinned engine, what is installed, and the route |
| `kirocrew kas remove` | Delete installed engine versions (`--version V` for one, `--yes` skips the confirmation) |
| `kirocrew kas login` | Sign the vault in with a device code, no browser needed on this host (`--provider builder_id\|idc\|google\|github`, default `builder_id`; `idc` needs `--start-url`, and takes `--region`) |
| `kirocrew kas whoami` | Show which Kiro identity the vault is signed in as (`--format text\|json`) |
| `kirocrew kas logout` | Remove every Kiro identity from the vault |
| `kirocrew kas accounts` | List or remove named Kiro sign-ins (`login`, `whoami` and `logout` take `--account <id>`; `login --label <text>` adds one) |
| `kirocrew kas accounts list` | List the named Kiro sign-ins and whether each is signed in |
| `kirocrew kas accounts remove` | Sign a named account out and remove it |
| `kirocrew kas route` | Print which program owns the Kiro sign-in here: `kas-bundle` or `kiro-cli` |
