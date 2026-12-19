# Service commands

Moved verbatim from the kirocrew-commands `SKILL.md` core.

| Command | Description |
|---------|-------------|
| `kirocrew service install` | Install and start as system service (sudo on Linux) |
| `kirocrew service install --headless` | Same, with no dashboard and loopback only; a later `service install` keeps it, `--no-headless` drops it |
| `kirocrew service uninstall` | Stop and remove system service (Linux: both system and per-user unit, each scope reported) |
| `kirocrew service status` | Show service status (systemctl/launchctl; Linux: system and per-user unit, each named), and whether it starts at the next boot or login |
| `kirocrew service disable` | Stop the service and keep it from starting at boot or login; it stays installed (`kirocrew stop` lasts only until then) |
| `kirocrew service enable` | Start the service and have it start at boot or login again |
