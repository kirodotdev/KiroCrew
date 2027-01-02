# Apps and the App Store

An **app** is a feature that ships as its own unit: it brings its own pages in the
dashboard, and it may also bring agents, skills, MCP tools, scheduled jobs and a
backend process. One app ships inside the Kiro Crew package (Workflows), and it is **off
until you turn it on**. Every other app, such as AWS Control, comes from the App Store:
you install it there, and turn it on and off there.

If you just want to look around: **sidebar → Apps**. The shipped app is already
on disk, so it needs **Enable**, not Install. An app with a page of its
own takes a sidebar entry the moment it is enabled.

## The App Store

Two main pages, one set of data:

| Page | Route | What it is for |
|---|---|---|
| **Discover** | `/apps` | The storefront: featured collections, a category rail, and every app the catalog offers. Install from here. The All apps list sorts by **Recommended** (the apps people open and keep most, drawn each day so apps with close scores take turns at the top, with two picks to explore among the first ten that also change each day) unless you pick **Name**, **Category** or **Recently updated** (newest update first, apps with no update date last); under Recommended a search lists its matches by name. |
| **Library** | `/apps/library` | Your installed apps as an icon grid: enabled apps first, disabled ones in their own section below. Click a tile to open the app; its ⋯ menu holds the actions that apply to it in its current state. |
| Detail | `/apps/detail/:name` | One app's description, screenshots, highlights, publisher and version. On the desktop app, another program can open it with `kirocrew://apps/detail/<name>`; the link shows the page and nothing more. |
| Updates | `/apps/-/updates` | Every pending update in one worklist, with **Update All**; below it, enabled apps with permissions waiting for approval. |
| Migration | `/apps/migrate/:name` | Guidance for an app that used to ship inside the package and no longer does. |

Discover's shelf comes from the published catalog at `apps.crew.kiro.dev`, cached for
an hour. When that fetch fails the store falls back to the small seed list bundled in
your install, so the page still renders — but it is a short shelf, and an app the
catalog alone carries is not on it until the fetch succeeds again. Library is
unaffected: it reads your own machine, so everything installed is still listed.
**Sources** (the gear in the Discover header) is where you add an organization's own
registry, or install a local directory from a path.

Installing or updating an App Store app needs git on this machine. Without it, the
install or update stops before it starts and leaves the app as it was: the page says
git is missing, links to a git download for your system, and offers **Retry**. On
Windows, Retry also finds a Git for Windows you install after the gateway started, for
all users or only for you, in its default folder. One installed in another folder is
found after you restart Kiro Crew.

Library's header has a **Discover apps** button that opens Discover. To take the
Discover row off the left rail, turn off **Show Discover in the sidebar** in
**Settings → Display → Sidebar**. The switch is kept per browser, like a sidebar pin.
While it is off, the app updates count shows on the Library row, and Discover still
opens from Search Everywhere and at `/apps`.

### Enable, disable, update, uninstall

- **Enable** is the activation gate. A disabled app contributes no pages, no agents,
  no skills, no crons and no backend process.
- **Disable** reverses all of that. Its data directory is kept.
- **Uninstall** applies to apps you installed; a shipped app cannot be uninstalled,
  only disabled. Uninstalling keeps the app's data by default, in place in the app's
  `data` folder. A copy of the data that an interrupted install, update or uninstall
  left beside the app is put back by itself when the app has no `data` folder. The
  uninstall stops before it changes anything, and says what to move, when the app
  folder or its `data` folder is a link, or when such a copy is not empty and the app
  also has a `data` folder. Pass
  `--purge-data` on the CLI to delete the data too — which is not reversible.
- **Pin** and **Unpin**, in a Library tile's ⋯ menu, control whether an enabled app
  shows in the sidebar; the tile's caption says which. They do not disable anything.

After Kiro Crew starts, an enabled app starts as soon as you open it or one of its
scheduled jobs is due. The others follow in the background, a few at a time. With many
apps that can take a minute or two, and an app you open meanwhile may say that it is still
starting. If a program outside Kiro Crew calls an app, use one whose maker gave it a fixed
port: those start first.

When Kiro Crew ends or restarts, each app's backend ends too. On Windows so do the programs
that backend started, unless the app's maker asked for them to go on.

No shipped app is on from a fresh install: everything waits for you. Three parts of
the dashboard used to be apps: the Command Bar that `Cmd+K` / `Ctrl+K` opens,
[Task Runner](task-runner.md), and Channels. Turn the Command Bar off or back on in
**Settings → General → Controls**. Task Runner is off by default; turn it on
in **Settings → Display → Sidebar**. Channels, a shared room where several agents work one
problem in the open with no private agent-to-agent messaging, is off until you turn
it on with `kirocrew app enable channels` (or
`kirocrew config set dashboard.channels_enabled true`); while it is on, Settings →
Display → Sidebar has its switch. `kirocrew app enable` and `app disable` work for all
three, and change the setting.

## What ships

Each line below is drawn from the app's own manifest description.

### Run work on its own

| App | What it does |
|---|---|
| **Workflows** (`workflows`) | Author, run and watch multi-phase agent runs written from a plain-language goal. See [workflows.md](workflows.md). |

No app that ships in the package needs the Kiro Crew **desktop app**. Workflows is
deliberately hidden from Discover and Library while disabled; reach it through the
features that use it, or enable it from the CLI.

## Where an app's pages live

A shipped app's page is at the route its manifest declares — Workflows' is `/workflows` —
and an app you installed yourself is hosted at `/apps/:name`. Either way the sidebar
entry is created for you; you do not need to know the route.

## Agents, skills and MCP tools an app brings

Enabling an app can add to your **agent picker** and your skill list, because an app
may ship its own. Registration happens on enable and is undone on disable.

An app's agents are registered under the app's own namespace, so two apps can ship an
agent with the same name without colliding. Its skills behave exactly like the skills in
[skills.md](skills.md). If it runs its own MCP server, that server's tools are merged into
the agents that are allowed them.

- **Agent tools.** An app can give your chats tools it serves itself. An app from
  another developer, or one installed from a folder, lists each tool only once you
  approve it on the app's page (or on the store's install card). An update that adds
  or changes a tool holds that tool back until you approve it again, and its other
  tools keep working. An app that used to ship with Kiro Crew keeps its tools exactly
  as Kiro Crew last shipped them with no approval; a tool it adds or changes later
  waits for your approval the same way. Each approved tool has a switch on the app's
  page.

An app can also declare command-line tools it wants on your `PATH`, such as `gh` or
`glab`. A missing one never blocks the
install: it is reported so you can see what is unmet, and only the part of the app
that needs it stops working.

Rather than finding `gh` on your `PATH`, an app can have the gateway run a fixed list
of `gh` commands for it with your `gh` login (`permissions.githubCli`). The trust
prompt lists those commands, a command added in an update waits on the app's page
until you approve it, and the app never sees the token. An app that opens pull requests
also lists the branches it owns (`branches factory/*`); it can then open, mark ready, edit
and re-request review only on pull requests from those branches in the same repository.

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
  is enabled, with **Approve these Kiro operations**, **Approve these permissions**
  (when only permissions an install leaves off wait and none of them is approved yet, as
  after an install), **Let its Bots skip asking** (when only that
  waits; it asks you to confirm) or **Approve new permissions**. The page or that question names the Bots
  the app made, and any Bot it makes later is included. That permission has no switch of
  its own; to make its Bots ask again, stop the app's grant, which stops the chats the
  app starts with it. **Disable**, under its name, turns the whole app off and
  pauses its grant until you enable it again. `kirocrew grants pause <id>` keeps the
  app on but refuses its grant until you resume it. `kirocrew grants revoke <id>` ends
  the grant for good; the app gets a new one the next time you enable it. Calls that
  only read may still run without asking.
  The app's Library tile and sidebar
  row wear a **Permissions waiting for approval** mark. When an update leaves new
  permissions waiting on an enabled app, the bell gets one note naming the app; it
  opens that page and approves nothing.

An agent's sandboxed shell cannot change an installed app's files under
`~/.kiro/crew/apps/<name>/`, which Kiro Crew runs later. The folder is read-only to it,
except the app's own `data` folder. That includes `data/.kirocrew-deps`, where an app's
Python packages are installed, so the shell can still change code the app's backend
loads from there. Kiro Crew's own steps still write the folder: an
install or update, a Node backend's `npm install` at start, and the app's lifecycle
scripts (`onEnable` and the like), each for its own app only. An app's running backend
can write only its `data` folder. An app whose manifest declares read-only folders or
credential files, or whose data Kiro Crew hides itself (Meetings, AWS Control), is not
sealed this way. None of this is enforced on Windows, with `agent.sandbox` `off`, or for a
macOS spawn delegated to kiro-cli's own sandbox.

### Private package registries

The steps that write an app's folder (a Node backend's `npm install` at start, the
lifecycle scripts of an app installed from a checkout, and a pip install of a requirements
file that has includes, constraints, local paths or direct URLs) do not read your
user-level tool config: `~/.npmrc`, your user `pip.conf` (`~/.config/pip/pip.conf` or
`~/.pip/pip.conf`), packages in your Python user site, or your global git config. An
agent's sandboxed shell can write those files, and these steps run with write access to
the app folder, so reading them would let the shell plant code there. Environment
variables such as `NPM_CONFIG_REGISTRY` or `PIP_INDEX_URL` do not reach these steps
either. On Windows they still read your user config.

To install from a private registry, put the setting in the tool's global config, which
these steps still read. For npm, use the npm Kiro Crew uses (nvm's first, then the one on
your `PATH`), in a shell where `NPM_CONFIG_PREFIX` and `NPM_CONFIG_GLOBALCONFIG` (in
either case) are unset, since these steps do not see them. Run each command below with an
empty user config, so a `prefix` in your own `~/.npmrc` cannot send it to another file.
`NPM_CONFIG_USERCONFIG=/dev/null npm config get globalconfig` prints the file. If the
registry serves one scope, set it with `NPM_CONFIG_USERCONFIG=/dev/null npm config set
@company:registry https://npm.example.com/ --location=global`; use plain `registry` only
for an endpoint that also serves public packages. Each `npm config set` rewrites that file
so every local account can read it, so keep auth tokens such as
`//npm.example.com/:_authToken=...` out of it unless no other account can open the folder
that holds it. For pip, put `index-url` in the global `pip.conf`:
`/Library/Application Support/pip/pip.conf` on macOS, or `/etc/pip.conf` on Linux.
`python3 -m pip config debug` lists every file pip reads.

The full boundary, including what revocation cannot reach, is in
[the app platform trust model](https://github.com/kirodotdev/KiroCrew/blob/main/docs/architecture/app-platform-trust-model.md)
— a contributor document in the repository, and the source of truth for this section.

## Updates and migration

Discover flags an app whose catalog version is newer than yours. `/apps/-/updates`
collects every one of those into a worklist with **Update All**; Library shows a
one-line hint pointing there, and each tile keeps its own Update button. A locked
built-in app, or an app that handles its own updates, shows no update there.

To skip the click, turn on **Update apps automatically** in Settings → About
(`app_updates.mode`, off by default). Kiro Crew then checks every 6 hours and
updates each app installed from the App Store or a registry once it is idle: no
turn in flight in its sessions, and none of its cron jobs running. It uses the
Update button's own steps. A version that asks for a new permission is not
installed; you get a note asking you to update it yourself. Each outcome posts
one note. `apps.<name>.auto_update` overrides the setting for one app: `always`
or `never`.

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

A later release stops shipping the built-in copy; Personal Shopper, Create Folders
From Project, Meetings, PPTX Maker, Agent Worlds, Design Tweak, Design Critique,
Notes, Papyrus, Spec Builder, Mochi, Research Lab, Crew Companion, Code Review Sage,
Files, Issue Radar, Ops Mission Control, Dev Fleet, Auto-Improvement and AWS Control no
longer ship one. Mochi's desktop pet, chat panel and their
windows are still drawn by the desktop app.
On that release a machine that already switched keeps running the app from its
own copy, as before. A machine that has not switched yet keeps the app's data, but
there is no built-in left to run, so the app is missing until the switch: Kiro
Crew fetches the repository version on the first start and the app is back after
the next restart. A machine that cannot reach GitHub keeps the data and stays
without the app until it can fetch.

## From the command line

```bash
kirocrew app list                      # installed apps
kirocrew app info workflows            # one app's details
kirocrew app enable workflows
kirocrew app disable workflows
kirocrew app install /path/to/my-app   # install a local app directory
kirocrew app install git@github.com:you/my-app.git   # ...or clone a GitHub or GitLab repository
kirocrew app update my-app             # re-copy it from that directory, keeping its data
kirocrew app update my-app --source /path/to/my-app-v2   # ...or from another directory
kirocrew app update my-app --approve-permissions         # allow what the new version adds without being asked
kirocrew app update my-app --in-place   # its folder is a git checkout you pulled: record the new version, move no file
kirocrew app uninstall my-app          # keeps app data
kirocrew app uninstall my-app --purge-data   # deletes it permanently
```

When a new version of an app can do more than the one you have, **Update** and **Sync** first
list what is new and ask once. The command lists it too and waits for your answer.

An app folder that is a git checkout is never replaced by an update, which would lose
its `.git`. After you `git pull` in it, `--in-place` brings the install record up to the
version the folder now holds and restarts the app. No file is moved, copied or deleted.
The folder no longer holds the version you approved, so the command lists everything
the pulled version can do at once and asks; a new grant still waits on the app's page.

`app list` has a PERMISSIONS column: `waiting` when the app's detail page asks you to
approve permissions, `-` when nothing waits, and `?` when the command cannot tell (in
an agent's sandboxed shell, or when the read fails). It only reports; you approve on
the detail page. **Apps → Updates** lists each enabled app that waits under **Permissions waiting for
approval**, each with a **Review permissions** button that opens its detail page.

An app whose code runs on every dashboard load shows a **Run on dashboard load** card on
its detail page: **Enabled**, **Approval needed** or **Not running**, with the command to
copy (`kirocrew app startup <name>` to approve, `--revoke` to withdraw). Run it in a
terminal on the gateway machine, then press **Check again**.

A git URL (`https://`, `ssh://` or `git@host:org/repo.git`) is cloned with your own git
setup, so it installs whenever you could `git clone` it yourself, private repositories
included. `--ref` picks a branch or tag, and `--subdirectory` names the folder holding
`app.json` when it is neither the repository root nor its only top-level app folder.
Each install keeps its clone in a new folder under `~/.kiro/crew/app-git-checkouts/`, and
prints where. To update the app, run `git -C <that folder> pull`, then
`kirocrew app update <app>`, or on native Windows press **Update** (or **Sync**) on the app's
page in the dashboard (after a `--ref <tag>` install, the command prints how to move to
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
