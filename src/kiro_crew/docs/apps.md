# Apps and the App Store

An **app** is a feature that ships as its own unit: it brings its own pages in the
dashboard, and it may also bring agents, skills, MCP tools, scheduled jobs and a
backend process. Nineteen apps ship inside the Kiro Crew package (Meetings,
Papyrus, Mochi, Dev Fleet, Notes and the rest), and almost all of them are **off
until you turn them on**. The App Store is where you turn them on, and where you
install apps that did not ship with your build.

If you just want to look around: **sidebar → Apps**. Everything shipped is already
on disk, so a shipped app needs **Enable**, not Install. An app with a page of its
own takes a sidebar entry the moment it is enabled.

## The App Store

Two main pages, one set of data:

| Page | Route | What it is for |
|---|---|---|
| **Discover** | `/apps` | The storefront: featured collections, a category rail, and every app the catalog offers. Install from here. |
| **Library** | `/apps/library` | Your installed apps as an icon grid: enabled apps first, disabled ones in their own section below. Click a tile to open the app; its ⋯ menu holds the actions that apply to it in its current state. |
| Detail | `/apps/detail/:name` | One app's description, screenshots, highlights, publisher and version. On the desktop app, another program can open it with `kirocrew://apps/detail/<name>`; the link shows the page and nothing more. |
| Updates | `/apps/-/updates` | Every pending update in one worklist, with **Update All**. |
| Migration | `/apps/migrate/:name` | Guidance for an app that used to ship inside the package and no longer does. |

Discover's shelf comes from the published catalog at `apps.crew.kiro.dev`, cached for
an hour. When that fetch fails the store falls back to the small seed list bundled in
your install, so the page still renders — but it is a short shelf, and an app the
catalog alone carries is not on it until the fetch succeeds again. Library is
unaffected: it reads your own machine, so everything installed is still listed.
**Sources** (the gear in the Discover header) is where you add an organization's own
registry, or install a local directory from a path.

Library's header has a **Discover apps** button that opens Discover. To take the
Discover row off the left rail, turn off **Show Discover in the sidebar** in
**Settings → Display → View**. The switch is kept per browser, like a sidebar pin.
While it is off, the app updates count shows on the Library row, and Discover still
opens from Search Everywhere and at `/apps`.

### Enable, disable, update, uninstall

- **Enable** is the activation gate. A disabled app contributes no pages, no agents,
  no skills, no crons and no backend process.
- **Disable** reverses all of that. Its data directory is kept.
- **Uninstall** applies to apps you installed; a shipped app cannot be uninstalled,
  only disabled. Uninstalling keeps the app's data by default. Pass `--purge-data` on
  the CLI to delete that too — which is not reversible.
- **Pin** and **Unpin**, in a Library tile's ⋯ menu, control whether an enabled app
  shows in the sidebar; the tile's caption says which. They do not disable anything.

No shipped app is on from a fresh install: everything waits for you. Three parts of
the dashboard used to be apps: the Command Bar that `Cmd+K` / `Ctrl+K` opens,
[Task Runner](task-runner.md), and Channels. Turn the first two off or back on in
**Settings → Display → View**. Channels, a shared room where several agents work one
problem in the open with no private agent-to-agent messaging, is off until you turn
it on with `kirocrew app enable channels` (or
`kirocrew config set dashboard.channels_enabled true`); while it is on, the same
Settings page has its switch. `kirocrew app enable` and `app disable` work for all
three, and change the setting.

## What ships

Each line below is drawn from the app's own manifest description.

### Build and ship software

| App | What it does |
|---|---|
| **Dev Fleet** (`dev-fleet`) | A control panel for working on Kiro Crew itself: every feature worktree with its pull-request state, and any of them brought up as a preview pod. |
| **Code Review Sage** (`code-review-sage`) | Deep-reviews GitHub pull requests and tells you which changes actually deserve your attention. |
| **Auto-Improvement** (`auto-improvement`) | Measures a GitHub repository before it changes it, then runs keep-or-revert improvement cycles against that metric. |
| **Issue Radar** (`issue-radar`) | An issue triage assistant that remembers — GitHub, GitLab and Azure DevOps items with suggested labels and a local findings ledger. |
| **Spec Builder** (`spec-builder`) | Spec-driven development in-app: a feature idea becomes Requirements → Design → Tasks, then an execution session. |
| **Design Tweak** (`design-tweak`) | Select elements in your live app preview and turn them into scoped, source-mapped edit requests for the agent. |
| **Design Critique** (`design-critique`) | A design critique you can run before you ask a colleague, from a screenshot, a flow, a Figma file, a repo or a live URL. |

### Write, present and record

| App | What it does |
|---|---|
| **Papyrus** (`papyrus`) | A LaTeX paper editor with live PDF preview and an AI co-author. |
| **PPTX Maker** (`pptx-maker`) | Describe the deck you want in chat and get a real `.pptx` back. |
| **Notes** (`md-notebook`) | A markdown notebook that lives in a git repository, so your notes are versioned and readable by any other editor. |
| **Meetings** (`meetings`) | An AI meeting assistant: live transcription, structured notes, and action items you review before filing. |

### Run work on its own

| App | What it does |
|---|---|
| **Workflows** (`workflows`) | Author, run and watch multi-phase agent runs written from a plain-language goal. See [workflows.md](workflows.md). |
| **Research Lab** (`auto-research`) | Multi-cycle research campaigns that keep working after you walk away. See [research-lab.md](research-lab.md). |
| **Ops Mission Control** (`ops-mission-control`) | An autonomous ops first responder: claims what fires, investigates it, proposes a fix, and keeps what it learns. |

### Your machine and your cloud

| App | What it does |
|---|---|
| **Files** (`file-explorer`) | Browse and read files on the machine running Kiro Crew, in tabs, with git status and folder search. Read-only by design. |
| **AWS Control** (`aws-control`) | Your cloud accounts in plain language, plus an S3-backed cloud drive with time-boxed share links. |

### Company while you work

| App | What it does |
|---|---|
| **Mochi** (`mochi`) | A desktop companion that lives on your screen, watches pages and feeds for you, and taps you on the shoulder only when something changed. |
| **Crew Companion** (`crew-companion`) | Paces your day: break nudges, plain-language reminders, a short breathing exercise, and session-finished alerts. Reminders are understood in English, Chinese and Korean (picked from the text's script, not the UI language); an unclear time gets a "when?" prompt instead of a guess. |
| **Agent Worlds** (`agent-worlds`) | Turns your running agents into characters in an animated pixel-art scene, so a glance tells you how busy Kiro Crew is. |

Mochi and Crew Companion need the Kiro Crew **desktop app** for their own windows;
enabling them from a browser works, but the window does not appear. Workflows is
deliberately hidden from Discover and Library while disabled; reach it through the
features that use it, or enable it from the CLI.

## Where an app's pages live

A shipped app's page is at the route its manifest declares — Mochi's is `/mochi` —
and an app you installed yourself is hosted at `/apps/:name`. Either way the sidebar
entry is created for you; you do not need to know the route.

## Agents, skills and MCP tools an app brings

Enabling an app can add to your **agent picker** and your skill list, because an app
may ship its own. Registration happens on enable and is undone on disable.

- **Agents.** Meetings ships three (a note taker, a sketch artist, a task
  extractor), PPTX Maker four, Mochi two and Auto-Improvement four. They are
  registered under the app's own namespace, so two apps can ship an agent with the
  same name without colliding.
- **Skills.** Code Review Sage, Design Critique, Design Tweak, Spec Builder,
  Auto-Improvement, Dev Fleet and Mochi each add one or more. They behave exactly
  like the skills in [skills.md](skills.md).
- **MCP tools.** Mochi and Auto-Improvement each run their own MCP server, and its
  tools are merged into the agents that are allowed them.
- **Scheduled jobs.** Ops Mission Control declares crons, which are registered on
  enable and removed on disable.

An app can also declare command-line tools it wants on your `PATH` — `gh` for Code
Review Sage, `pdflatex` or `tectonic` for Papyrus, `aws` and `gh` for Ops Mission
Control, `gh` / `glab` / `az` for Issue Radar. A missing one never blocks the
install: it is reported so you can see what is unmet, and only the part of the app
that needs it stops working.

## Permissions and trust

**Enabling an app runs its code with the same privileges as Kiro Crew itself.** App
Python is loaded into the gateway process; the manifest's `permissions` block gates
the SDK tool surface handed to the app, not its imports, filesystem, network or
subprocess use. There is no process-level sandbox around app code. So the honest rule
is the simple one: only enable apps you trust.

Kiro Crew makes the boundary explicit rather than pretending it is not there:

- **Shipped apps are trusted like core.** Anything loaded from outside the package is
  third-party.
- **Third-party execution is deny-by-default.** A third-party app is refused until
  you grant it trust. The refusal becomes a consent dialog naming what the app
  receives; confirming it grants trust to **that app only** and retries the action.
- **Turning trust off revokes it.** The app's tracked backend process is stopped —
  at the moment you change the setting, at the next gateway start, and by a periodic
  liveness check that re-reads the policy. It is never a label that changes nothing.
- **Every app load is audited** in the Security Event Log with its trust class.
- **What an install or update holds back waits on the app's detail page**
  (`/apps/detail/<name>`), also for an app already installed: a permission the install
  did not approve, or one an update added, such as a Kiro operation the app calls with
  your Kiro sign-in. The app runs without it until you approve it there, while the app
  is enabled, with **Approve these Kiro operations** or **Approve new permissions**.

The full boundary, including what revocation cannot reach, is in
[the app platform trust model](https://github.com/kirodotdev/KiroCrew/blob/main/docs/architecture/app-platform-trust-model.md)
— a contributor document in the repository, and the source of truth for this section.

## Updates and migration

Discover flags an app whose catalog version is newer than yours. `/apps/-/updates`
collects every one of those into a worklist with **Update All**; Library shows a
one-line hint pointing there, and each tile keeps its own Update button.

`/apps/migrate/:name` handles a different case: an app that used to ship inside the
package and now lives outside it. The page tells you whether to install the external
version, or clean up what the old one left behind. Your app data is not touched
either way.

Some built-in apps move to their own repository. When one of yours does, there is
nothing to do: Kiro Crew fetches the repository version in the background and
switches the app over the next time it starts, keeping your data, your settings,
its permissions and whether it is enabled. Until then the built-in keeps running.
Only a Kiro Crew release that supports the switch makes it; on an earlier one the
built-in keeps running unchanged. If the switch cannot happen yet (for example an
app admission policy on this machine refuses it), the app's page says why, and the
built-in keeps running. Once the cause is fixed, the next start prepares the switch
and the start after that makes it.
After the switch the app updates and uninstalls like any App Store app, and once
uninstalled it stays uninstalled.

A later release stops shipping the built-in copy; Personal Shopper and Create
Folders From Project no longer ship one.
On that release a machine that already switched keeps running the app from its
own copy, as before. A machine that has not switched yet keeps the app's data, but
there is no built-in left to run, so the app is missing until the switch: Kiro
Crew fetches the repository version on the first start and the app is back after
the next restart. A machine that cannot reach GitHub keeps the data and stays
without the app until it can fetch.

## From the command line

```bash
kirocrew app list                      # installed apps
kirocrew app info meetings             # one app's details
kirocrew app enable meetings
kirocrew app disable meetings
kirocrew app install /path/to/my-app   # install a local app directory
kirocrew app install git@github.com:you/my-app.git   # ...or clone a GitHub or GitLab repository
kirocrew app update my-app             # re-copy it from that directory, keeping its data
kirocrew app update my-app --source /path/to/my-app-v2   # ...or from another directory
kirocrew app uninstall my-app          # keeps app data
kirocrew app uninstall my-app --purge-data   # deletes it permanently
```

A git URL (`https://`, `ssh://` or `git@host:org/repo.git`) is cloned with your own git
setup, so it installs whenever you could `git clone` it yourself, private repositories
included. `--ref` picks a branch or tag, and `--subdirectory` names the folder holding
`app.json` when it is neither the repository root nor its only top-level app folder.
Each install keeps its clone in a new folder under `~/.kiro/crew/app-git-checkouts/`, and
prints where. To update the app, run `git -C <that folder> pull`, then
`kirocrew app update <app>` (after a `--ref <tag>` install, the command prints how to move to
another tag). Old clones are never deleted for you: remove one once its app is uninstalled. A URL with a password
or token in it, or a plaintext `http://` or `git://` URL, is refused: use an SSH key or a
git credential helper instead.

`update` is what the Update (or Sync) button on an app's page does, from a terminal: the
running gateway stops the app, replaces its files, keeps its data and whether it
was enabled, and starts it again. It needs the gateway running; with none to
reach it changes nothing and says so. It is not available on native Windows; there,
press Update (or Sync) on the app's page.

Four more subcommands exist for people building apps rather than using them:
`import` converts a manifest-declared plugin package into an app directory, `init`
scaffolds a new app, `dev` toggles dev mode (no-store UI serving plus live reload on
file change), and `mcp` runs an app's MCP server on stdio — kiro-cli spawns that one,
you do not type it.

## Writing your own

The App Kit is the developer documentation: scaffolding, every `app.json` field, the
SDK surface, publishing, and migrating across a breaking platform version. It lives
in the repository, not in this package —
[docs/app-kit/](https://github.com/kirodotdev/KiroCrew/blob/main/docs/app-kit/README.md).

Kiro Crew answers some paths in an app's own namespace itself, such as `config`,
`enable` and, from App Kit level 12, `kiro` (`POST /api/apps/<name>/kiro/<operation>`).
An app route that one of them also matches is not reached at that path, and the
gateway log names each such route when the app loads. An app that served its own
`/kiro/` routes declares its operations in `permissions.kiroOperations` instead
([Kiro calls](https://github.com/kirodotdev/KiroCrew/blob/main/docs/app-kit/api-reference.md#kiro-calls)).

A new app, first-party included, ships from a dedicated GitHub repository listed in
the App Store's official registry
([kirodotdev/KiroCrewApps](https://github.com/kirodotdev/KiroCrewApps)); Kiro Crew
does not take new apps into the package itself. The apps that
ship inside the package today keep working as described above.

## See also

- [MCP Apps](mcp-apps.md) — a different feature with a similar name: rendering an
  MCP tool's interactive output inside a chat message.
- [Dashboard](dashboard.md) — the pages an app's own page sits beside.
- [Skills](skills.md) and [Agents](agents.md) — what an app's skills and agents join.
