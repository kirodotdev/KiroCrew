# Runners on E2B or SPACE

A Kiro Crew Server can start a sandbox for each chat that needs a runner and stop it
when the chat ends. The sandboxes come from [E2B](https://e2b.dev), a hosted service,
or from [SPACE](https://github.com/perplexityai/SPACE), which you run yourself and
which answers E2B's API. How it works inside is in
[kirocrew-server: Cloud sandbox pools](../system-specs/modules/kirocrew-server.md#cloud-sandbox-pools-poolscloud_sandboxes-poolscloud_runners-poolscloud_e2b-poolssuspend-poolsapi_cloud-poolsstore_cloud).

What has been tried:

| | Status |
|---|---|
| SPACE on one Linux machine (Kind), at commit `b1dc9a47c` | Chats ran on it, from a hand-made template with the same parts |
| Hosted E2B | Not tried |
| The template files the portal gives you | Built with Docker, both as they are and as E2B's Python SDK reads them. A runner started from each connected to a server. Built on that SPACE too, with the wheel copied by its exact name, as `build_template.py` now does: the sandbox had Claude Code and the runner command and could reach the server. No chat has run on it yet. Not built on hosted E2B |

## Before you start

**The sandboxes must reach the server.** A runner in a sandbox calls the server at
the `public_url` in `server.json`, and the server answers `421` to any other host
name. `http://127.0.0.1:…` works only on the server's own machine, so set
`public_url` to an address the sandboxes can open, then restart the server.

## Build the template

Every sandbox starts from a template that holds Kiro Crew and Claude Code. The steps
are the same for E2B and SPACE, and need Python 3.10 or later. The build itself runs on
E2B or SPACE.

1. **Get the files.** In the portal, open **Runners**, choose **Add pool**, pick
   **E2B compatible**, open **Build a template** and choose **Download all**. For SPACE,
   type its **API address** first. Unpack the files into an empty folder.
2. **Add Kiro Crew.** Put one Kiro Crew wheel in the same folder. It needs the
   `kirocrew server runner` command, which released versions do not have yet, so
   build it from the source your server runs:

   ```bash
   make wheel
   cp dist/kirocrew-*.whl <your folder>/
   ```

   Once a release has the command, download its wheel instead
   ([install](install.md) names the address). A wheel without it stops the build.
3. **Build.** In the folder, run the command the window shows, with your API key in place
   of `...`. The template is called `kirocrew-runner`, which goes in **Template**.

Build it again whenever you update the server, so both run the same version.

What is in it: Debian with Python 3.12, `git`, `curl`, `ripgrep`, Node 22 and Claude Code
at the version Kiro Crew is tested with. To add tools of your own, add `RUN` lines to
`e2b.Dockerfile` before building. To check your changes first, run
`docker build -f e2b.Dockerfile .` in the folder.

To try the finished template by hand with E2B's SDK, create the sandbox with
`allow_internet_access=True`, as the server does. Without it, a sandbox on SPACE reaches
nothing outside.

## E2B

1. Copy an API key from your E2B dashboard and [build the template](#build-the-template)
   with it.
2. In the portal, open **Runners**, choose **Add pool**, name it and pick
   **E2B compatible**. Leave **API address** empty.
3. Paste the key, and put `kirocrew-runner` in **Template**.
4. Set **Most sandboxes at once** and choose **Create pool**. The window then says whether
   E2B answered.

## SPACE

### 1. Run SPACE

Follow [SPACE's installation guide](https://space.docs.perplexity.ai/guide/installation.html).
The one-machine setup needs x86_64 Linux with `/dev/kvm`, loop devices, btrfs and
privileged Docker. Its scripts are in SPACE's `infra/space/kind/scripts`:

```bash
export SPACE_KIND_CLUSTER=space-local SPACE_KIND_IMAGE_BUILDER=docker
./install-prereqs.sh
./install-fc-vendor.sh
./up.sh
```

### 2. Give it a name

SPACE tells requests apart by host name and answers only the names it is given. Add
yours to `ecwHosts` in `values.yaml` of both charts, `space-api-local` and
`space-data-plane-local` (under `infra/space/kind/charts`), then run `up.sh` again:

```yaml
ecwHosts:
  - {"apiHost": "api.space.localtest.me", "host": "space.localtest.me"}
```

`localtest.me` and every name under it resolve to `127.0.0.1`, which suits a SPACE on
the server's own machine. Anywhere else, use names of your own over `https`.

### 3. Make a key

From the SPACE checkout. The key is printed once:

```bash
scripts/seed-api-key.sh --bootstrap-org ecw-local --bootstrap-org-name "Local ECW" \
  --bootstrap-user ecw-local@example.test --name kirocrew \
  --execute --context kind-space-local --namespace space
```

### 4. Add the pool

In the portal, open **Runners**, choose **Add pool**, name it and pick
**E2B compatible**. With SPACE's default ports on the server's own machine:

| Field | Value |
|---|---|
| API address | `http://api.space.localtest.me:8080` |
| Sandbox domain (shown once an address is typed) | `space.localtest.me:8090` |
| Connect to | `127.0.0.1` |
| API key | the key from step 3 |
| Template | `kirocrew-runner`, once you have [built it](#build-the-template) |

Plain `http` is accepted only with **Connect to** set to this machine. For a SPACE
elsewhere, give its `https` address and leave **Connect to** empty.

**Build a template** in the same window puts these addresses into its command.

## Use the pool

Turn on **Let everyone pick it in "Run this chat on"** when you add the pool, and it
appears there under the pool's name. That makes a compute group holding this pool,
which you can change under **Runners**.

## When something fails

| What you see | What to do |
|---|---|
| The provider refused the API key | Choose **Change settings** and paste the key again. On SPACE, make a new one with step 3. |
| Any other error listing sandboxes on SPACE | Check that the API address's host name is in `ecwHosts` in both charts. |
| Sandboxes start and stop within five minutes, and no runner appears | The sandboxes cannot reach `public_url`, or call it by another name. |
| `the template has no kirocrew command` | [Build the template](#build-the-template) again and use its name in **Template**. |
| `Claude native binary not found for linux-x64` | Build the template from the portal's files, which fetch it. |
| `invalid choice: 'server'` or `'runner'` while building | The wheel is a release without the runner. Build one from source, as in step 2. |
| `tar payload source path not found: kirocrew-*.whl` while building on SPACE | Download the files again: an older `build_template.py` copied the wheel by a pattern. |
| Nothing starts | Set **Most sandboxes at once** above 0 and turn on **Start sandboxes on demand**. |
