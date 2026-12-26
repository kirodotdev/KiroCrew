# Pods and browsing commands

Moved verbatim from the kirocrew-commands `SKILL.md` core.

## Pods (Isolated Worktree Test Instances)

Ephemeral, full-stack Kiro Crew gateways — one per feature worktree — that run on
their own port + isolated `KIROCREW_HOME` and never touch the live `:5476`
gateway or shared data. Linux `systemd --user`, macOS `launchd`, Windows Task
Scheduler, or a detached process on Linux not booted with systemd. `<wt>` is a worktree name
(resolved by directory basename or `feat/<name>` branch convention).

| Command | Description |
|---------|-------------|
| `kirocrew pod install` | Lay down the systemd --user template unit (once per machine; Linux only, a no-op elsewhere) |
| `kirocrew pod provision <wt>` | Build the worktree's venv + SPA dist (the on-ramp) |
| `kirocrew pod up <wt>` | Bring up an isolated pod (auto-builds venv; fails if dist missing) |
| `kirocrew pod up <wt> --provision` | Provision (venv + dist build) then bring up |
| `kirocrew pod up <wt> --json` | Bring up and print `{base_url, token, port}` as JSON |
| `kirocrew pod up <wt> --checkout PATH` | Boot PATH (resolved once to its real path) instead of the resolved worktree; refuses if the pod is pinned to another checkout |
| `kirocrew pod ls` | List running pods |
| `kirocrew pod ls --json --orphans` | Print `{pods, orphans}`: the usual rows plus every pod HOME left behind, with `age` (seconds) and `unused` |
| `kirocrew pod ls --json --usage` | Add `usage` to each row: the unit's `memory_current`, `memory_max`, `cpu_usage_nsec`, `tasks_current` and `invocation_id` on Linux, `null` elsewhere; every row also names `provisioned` (`{venv, dist}` or `null`) |
| `kirocrew pod status <wt>` | Up/down + health for one pod |
| `kirocrew pod token <wt>` | (Re)mint a dashboard token for a running pod |
| `kirocrew pod url <wt>` | Print the pod's base URL |
| `kirocrew pod logs <wt> -n N` | Tail the pod's journal |
| `kirocrew pod down <wt>` | Evict the pod and delete its isolated HOME |
| `kirocrew pod down <wt> --expect-checkout PATH` | Stop and reclaim only if the pod is pinned to that checkout; any other pin, none, or an unreadable one refuses and stops nothing |
| `kirocrew pod down <wt> --expect-checkout PATH --expect-missing` | Also refuse while anything (a link included) is still at PATH |
| `kirocrew pod down <wt> --json` | Print `{name, outcome, pin, checkout, was_up, had_home, refused, error}`; `outcome` is `stopped`, `reclaimed`, `handed_over` or `failed`, and only the first two exit 0 |
| `kirocrew pod restart <wt>` | Restart a pod in place, keeping its home; `--memory` and `--cpu` apply new ceilings (`--json`, `--wait-secs`) |
| `kirocrew pod prune` | Bulk-reclaim orphaned pod HOMEs (`--older-than 3d` by default, `--all`, `--dry-run`, `--json`) |
| `kirocrew pod scenarios` | List the seed scenarios `pod up --seed <scenario>` accepts (`--json`) |
| `kirocrew pod exec <wt> -- <args>` | Run a kirocrew command against a pod, using the pod's own binary and data |
| `kirocrew pod api <wt> <METHOD> <path>` | Call a running pod's HTTP API with its own token; prints `{name, method, path, status, ok, body}` |
| `kirocrew pod api <wt> POST config --data '{…}' --allow-write` | GET and HEAD are permitted by default; every other method needs `--allow-write` |

**Platform:** Linux (`systemd --user`), macOS (`launchd`; no memory/CPU ceiling)
and Windows (Task Scheduler; no restart on crash, `pod api` unsupported). A Linux
host not booted with systemd (a plain Docker or hosted dev container, where
`/run/systemd/system` is missing) runs each pod as a detached process tracked by
a run record: no memory, CPU or task ceiling and no restart on crash. It needs
a kernel with pidfd (5.3 or later) and a host that allows `pidfd_send_signal`;
where a seccomp profile denies it, every pod start refuses, so use
`./dev-backend.sh` there.
`pod up` and `pod restart` say so, and `pod status --json` and
each `pod ls --json` row carry `backend` and `not_enforced`. `KIROCREW_POD_BACKEND=systemd` keeps such a host on the
systemd backend. A host booted with systemd whose user manager is down keeps
the systemd refusal. On a host with none of those, every service-manager verb refuses with a one-line
message pointing at `./dev-backend.sh` — it does not crash, and `pod install`
writes no unit file. `pod url` works anywhere (pure computation).

Port derivation: `base + (cksum(name) % 199) + 1` (base `7810` → `7811..8009`).
Override with `PORT=` in `~/.kiro/crew/pods/<name>.env`.

`kirocrew pod --help` lists every verb and its flags.

## Browsing (`browser` MCP tool)

Browsing is not a `kirocrew` subcommand. It is the **`browser` MCP tool**:
`op=navigate|back|snapshot|read|click|drag|scroll|type|fill|paste|press_key|dispatch_key|hover|select_option|upload|wait_for|wait_for_element|wait_for_network_idle|console|screenshot|tabs|dialog|reflex|js|cdp|http_get|iframe_target|set_appearance|resize|ask`.
It drives one browser the gateway owns (the user's own Chrome where there is
one, Edge on Windows without Chrome, otherwise Kiro's headless Chromium), and the
user watches the page live in the chat, where one click takes over. It opens
public `http(s)` URLs only, plus local origins (loopback, a dev name or a
private-network IPv4 address) the user listed under
**Settings → Browser → Local preview origins**.

| Op | Description |
|----|-------------|
| `navigate {url}` | Open a page (returns URL and title) |
| `snapshot` | The page as an outline with element refs (`e5`); re-run after every page change |
| `read {format?, ref?, offset?}` | Read the page's text, not only the screen; `format: "html"` gives the structure of the top document's light DOM instead, or of `ref`'s subtree (in a same-origin frame or an open shadow root too): its tags with only a fixed set of attributes (ids, classes, roles, links, image sources; no `data-*`, `style` or `title`), each text left out and shown as `…` (the text format gives the words), field values and secrets blanked, no nested shadow roots or frames. `ref` scopes it to one element and a long page names the next `offset`. An unselected tab or a closed section (`details`) is left out, so click the tab or open the section first. |
| `click {ref \| x,y}` / `type {ref?, text, submit?}` | Act on an element from a snapshot; `type` refuses a password field. `type {ref?, steps: [{text} \| {key, modifiers?}]}` runs ordered text and key steps in one call |
| `paste {ref?, text, html?}` | Put rich content (a table, headings, lists) into the field as a clipboard paste would, without touching the user's clipboard; refused where `type` is |
| `upload {ref \| x,y, path, via?}` | Give the page local files: `path` is one absolute path or a list of up to 10, each a file, a folder or a glob (at most 100 files, 25 MiB in all). `via`: `input` (default) for a file field the snapshot marks `[file]`, `chooser` for the file picker a button opens, `drop` for a drop zone; a folder goes into a folder field or onto a drop zone. It asks on a card unless YOLO, trust all tools or an act grant on that site covers it; a file in a folder the strict sandbox hides always asks |
| `screenshot` | Write a PNG, return its absolute path; show it with `![..](path)` |
| `tabs {action: list\|switch\|new\|close}` | The tabs this chat opened, and only those; `list` also shows its subagents' tabs under `reporting`, read-only |

**Browsing workflow:** load the `web-browse`, `web-verify`, or `browser-auth`
skill for the task. A sign-in, CAPTCHA or 2FA is the user's step: use the `ask`
op (the tool's description lists its args), or ask them to take over the live
view; your next op waits until they hand it back, then runs.

**Setup:** **Settings → Browser** installs the engine on the gateway's machine
and, on a desktop, connects the user's own Chrome (enable
`chrome://inspect/#remote-debugging` once, then Allow). A tool reply that
browsing is not set up points there; a `capabilities.browse` policy denial is
final. The old Playwright CLI install is gone: `kirocrew doctor` reports a
leftover prefix without touching it.
