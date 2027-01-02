# Flags, isolated preview and agent specs

Moved verbatim from the kirocrew-worktree-dev `SKILL.md` core.

## Flags and isolated preview

Flags belong in the RUNNING instance's `$KIROCREW_HOME/config.json`, not in code.
The live gateway uses the shared home; `dev-backend.sh` uses `.kirocrew-dev/`;
each pod has its own home. Editing production config cannot enable a preview
flag. Check the right instance's flag before blaming the bundle. Config's live
fingerprint cache picks up edits without a restart, except fields marked
`restart=True` (the schema's `requiresRestart`), which need that instance
restarted; live flags persist across live-worktree switches.

Green gates are the floor. Preview is optional where unit coverage suffices;
when verifying changed UI, load `web-verify` and inspect the rendered change.
Prefer a disposable isolated pod, built first with venv and dist:

```bash
kirocrew pod up <worktree-name> --json
kirocrew pod up <worktree-name> --seed minimal --json
kirocrew pod down <worktree-name>
```

`kirocrew pod --help` is authoritative. `--provision` runs the build on-ramp.
`--seed` names shipped fixtures (`pod scenarios` lists them); an unknown name is
refused, while a path is the sanitized config-only form. Other boot flags:

- `--crons` enables its scheduler; the default is `--no-crons`.
- `--no-embeddings` avoids GGUF download and vectors in this pod only; search uses
  keyword fallback, useful for ingestion tests. The real home's model is untouched.
- `--ttl` bounds the dashboard token (default `2h`). Re-up a stopped pod to change
  boot flags. `pod token` re-mints a token; `pod url` prints the base URL without it.

Pods need Linux `systemd --user` or macOS `launchd`; run `kirocrew pod install`
once per host. A Linux container not booted with systemd runs pods as detached
processes instead, with no resource ceilings; that needs pidfd (kernel 5.3 or
later) and `pidfd_send_signal` allowed, else use `./dev-backend.sh`. See [pod platform requirements](../../../../pod/README.md).
Every verb above talks to that per-user service manager. On Linux, Kiro Crew's
own sandbox hides that manager and the session bus from an agent's shell, so
all of them fail to connect there; an agent session behind an outer sandbox with
its own user namespace gets `Permission denied` from them too, and
`systemctl --user is-system-running` says which case you are in. The
`pod_up` / `pod_restart` / `pod_down` / `pod_status` / `pod_ls` tools do the same work through the
gateway, which holds the host bus, and `pod_up` returns the `{base_url, port,
checkout}` handle directly, with no token. `pod_provision_start` /
`pod_provision_status` do the work of `pod provision`, and `pod_api` sends one
authenticated GET or HEAD to a pod without handing you its token. On a gateway
at App Kit level 106, with a Dev Fleet whose `pod_api` takes a write method, it
can also drive the pod's chats: send a message (`POST /api/chat`) or retitle a
chat. Config patches and file writes are the owner's own `kirocrew pod api ... --allow-write`. They need the
Dev Fleet app enabled.
`pod ls`, `status`, `logs`, `provision`, `prune`, `exec` and `api` cover inspection,
provisioning, removal of gone worktrees, in-pod commands and HTTP probes.
Without a service manager, or for a foreground debugger, run `./dev-backend.sh`
from the worktree. It uses an isolated port/home and `PYTHONPATH=src`; Ctrl+C
stops it, and rerunning picks up code changes. Reclaim its process and dev home
yourself. Never use the live gateway instead.

A healthy pod proves only boot. For behavior proof, follow
`docs/guides/worktree-verification-recipes.md`: select the owning endpoint from
the feature map, assert seeded state, run the pod-e2e Playwright harness (it
ships with the Dev Fleet app) and preserve screenshots. Treat commands marked forthcoming as absent until help
lists them, and a session-control HTTP 403 as a gap, not successful proof.

### Agent/MCP specs are a separate isolation axis

`KIROCREW_HOME` isolates config, DB and sessions, NOT machine-wide
`~/.kiro/agents/*.json`. An ephemeral gateway refuses to rewrite that shared
agent home so its MCP paths cannot outlive its venv. The warning is protection,
not a failure: preview uses the real install's specs and MCP servers. A preview
therefore does NOT exercise changes to `mcp-core`, `mcp-cron` or `mcp-computer`.
Use unit tests; any temporary change to the real spec requires explicit user
authorization and restoration afterwards.

Do not bypass this with `KIRO_HOME`: it also moves sessions, settings, skills
and steering, while remaining host-path readers can break resume. It is not yet
a complete preview-isolation switch.
