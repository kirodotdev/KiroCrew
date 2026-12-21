---
title: Crew's own memory is copied to the Kiro account and can be loaded once into a new Crew
status: draft
author: garretmoon, with Kiro Crew
created: 2026-12-21
last-audited: 2026-12-21
audited-at: 8e56740fae
doc-pr: 56454
implementation-prs: [56249]
tracking-issues: [23020]
supersedes: []
superseded-by: []
---

# RFC: Crew's own memory is copied to the Kiro account and can be loaded once into a new Crew

**Status:** draft. Nothing of it is on main; it changes no code. The implementation is open
as #56249 and is not merged. Acceptance is requested from a maintainer: this RFC asks for a
product-shape decision (memory leaves the machine by default) that only a maintainer can
take. Crew code was read on main at `8e56740fae`; statements about the implementation were
read on the head of #56249 and are marked as such.

## 1. Summary

Crew keeps what it learns in local stores under the data home: lessons, facts and
preferences, episodes, two Markdown documents and dated history, in one Global store and
one private store per crewmate. Today that memory exists on one machine. A person who
installs Crew on a second machine, or replaces a machine, starts with nothing.

This RFC proposes four things:

1. **Upload.** A background pass copies the saved memory of a personal Crew to the
   signed-in person's Kiro account, through the Kiro memory service. Kiro Files shows it.
   Crew keeps reading and writing its local stores exactly as before; nothing reads the
   cloud during a chat.
2. **The default and the controls.** The upload is on by default for a signed-in account
   whose own Kiro memory sync is on. Two controls on the machine turn it off: a setting
   of the owner (`memory.cloud_sync_enabled`) and a row an administrator sets in
   `security_policy.json` (`capabilities.memory_cloud_sync`). When either is off, Crew sends
   no request of this feature at all.
3. **Deletion from Kiro Files.** One change comes down: a memory the person deletes in
   Kiro Files is deleted in the Crew it came from, on that Crew's next pass.
4. **One-time load.** A new, empty Crew can load the memory of one earlier Crew of the same
   account, once, from the first-run page or from the owner's terminal. After that the two
   are separate instances.

The question for a maintainer is in [§12](#12-open-questions): whether the upload may be
on by default, and with which controls.

## 2. Motivation

### 2.1 Current state on main

- No Crew code sends Crew's own memory anywhere. `git grep` at `8e56740fae` finds no
  `PutMemory`, `DeleteMemory` or `ListMemoryChanges` call under `src/`, and no
  `memory_cloud_sync` package.
- `rfc-kiro-memory-source.md` (accepted) covers a different store: the Kiro agent engine's
  own memories, which Crew shows as one more source on the Memory page. Its non-goals
  rule out writing through the Kiro cloud memory service for *those* memories. It says
  nothing about Crew's built-in stores.
- `rfc-remote-crew-memory-sharing.md` is `draft` and covers a remote Crew reading another
  Crew's memory live. It is not a copy to the person's account.
- The LTS baseline calls memory local: `BASELINE_UNGATED` in
  `src/kiro_crew/platform/governance_parts/baseline.py` keeps `capabilities.memory_writes`
  open with the reason "its data is local and never leaves the machine".
- A person can move memory by hand today: `kirocrew memory export` and `import`, the
  snapshot and portability archives, and `scripts/sync-to-remote.sh`.

### 2.2 The problem

A person signs in to Kiro on a second machine and expects Crew to know what it learned on
the first. It does not, and nothing tells them how to bring it over. The manual paths need
both machines reachable at once and a terminal. A lost or wiped machine takes its memory
with it.

The person also cannot see, outside Crew, what Crew has saved about them, or remove an
item without opening the Crew that holds it.

## 3. Goals

1. A signed-in person's Crew memory is kept in their own Kiro account, where Kiro Files
   lists it.
2. The person, and an administrator, can each turn this off on the machine, and off means
   nothing is sent.
3. A memory the person deletes in Kiro Files stops being used by the Crew it came from.
4. A new Crew can start with the memory of an earlier Crew of the same account.
5. Crew's behaviour in a chat does not depend on the network: recall, injection and writes
   stay local.

## 4. Non-goals

| Not in this RFC | Why |
|---|---|
| Two-way sync, or one memory shared live by several Crews | Each Crew stays the only writer of its own stores. Merging edits from several machines needs conflict rules this RFC does not design. |
| Reading the cloud during a chat | Recall must not depend on the network or the service. |
| Edits made in Kiro Files coming down | Only a delete comes down. An edit there has no defined meaning for a local row with its own provenance and validity. |
| Loading into a Crew that already holds memory | A load into an empty home needs no merge. A merge needs its own decision. |
| A Shared Crew | Its stores hold several people's memory and the sign-in is one person's. |
| A store a memory provider replaces | The provider owns that memory. |
| Sessions, transcripts, embeddings, indexes, review proposals | Not saved memory. Issue #23020 also asks for sessions; this RFC covers memory only. |
| Kiro engine memories | Covered by `rfc-kiro-memory-source.md`. Crew's records live in their own namespaces, so Kiro's agents do not read them. |
| A complete backup of a Crew home | Credentials, agent settings and named V1 stores are not copied. |

## 5. Design

### 5.1 What is uploaded

One cloud namespace per Crew instance (`CREW-<instance id>`), holding every store of that
instance, plus one record per instance in a registry namespace (id, name, host name, Crew
version, last sync). The instance id is minted once per data home.

A kind of item is uploaded only when both ways back exist for it: a delete made in Kiro
Files can be applied to it locally, and a load can rebuild it in a new home.

| Kind | Uploaded |
|---|---|
| Lessons (rules and findings) in the index | yes |
| Facts and preferences in the built-in key namespaces | yes |
| Episodes that carry their recall-validity record | yes |
| The two Markdown documents (`preferences`, `projects`), Global and per crewmate, when they hold something | yes |
| History days | yes |
| Lessons that exist only in the legacy lessons file | no: a loaded home has no such file |
| Facts under a key namespace the home's own configuration adds | no: the load does not copy that configuration |

Every item is sent with credentials and exfiltration URLs redacted. The local item keeps
its text. An item past the service's size bounds is held and never sent shortened.

### 5.2 The default, and the three controls

The upload runs when all of these allow it. The first two are read on the machine before
any request is signed; the third is applied by the Kiro service.

| Control | Who sets it | Default | Off means |
|---|---|---|---|
| `memory.cloud_sync_enabled` | the owner: Settings → Advanced, `kirocrew config set`, or `config.json` | on | no registration, upload, listing or download request is made |
| `capabilities.memory_cloud_sync` in `security_policy.json` | an administrator | permitted when no policy names it; **off in an LTS build** until a policy names it | the same, and the owner's setting cannot be switched on from the dashboard or `kirocrew config set` |
| the account's and organization's memory sync | the person or their organization, in Kiro | Kiro's own | the service refuses each request; Crew retries hourly |

A configuration file that cannot be read is treated as off, because the loader would
otherwise serve the default. A policy that cannot be evaluated is treated as forbidding.
A refusal by the policy is written to the security event log.

Turning the upload off stops the exchange. It deletes nothing: what the account already
holds stays until the person deletes it in Kiro Files.

**Why on by default is proposed.** The feature answers "my new Crew knows nothing" only if
the first Crew uploaded before the person needed it. Opt-in would leave most people with
nothing to load on the day they need it. The data goes to the person's own account, under
a switch Kiro already gives them for memory sync, and Kiro's own agents do not read it.
The cost is that memory text leaves the machine for every signed-in person who has not
turned something off, which is why this is a maintainer's decision and not the author's.

### 5.3 Deletion from Kiro Files

Each pass asks the service which records were removed since its last cursor, and deletes
the local item paired with each one:

- an index row (lesson, fact, episode) through the memory provider's own delete, as the
  owner's delete on the Memory page does;
- a Markdown document by writing the blank form a store with nothing saved holds;
- a history day by emptying that day.

A record that is merely missing from a listing deletes nothing. A memory the person
deleted and Crew later learns again is a new item and is uploaded under a new record id.
A pass that would delete at least 20 records and more than half of what it has uploaded
holds those deletions and logs a warning.

Deleting an item locally deletes its cloud record only when the store holds the row's
tombstone. A missing file or an emptied document is not treated as proof of a deletion.

### 5.4 The one-time load into a new home

Two entry points, both for the machine owner only:

- **First-run page.** A step of its own in first run lists the account's other Crew
  instances (name, last sync). The owner picks one and confirms. Crew downloads a snapshot
  from Kiro Files, builds a complete new set of stores beside the live ones, checks that
  the source did not change while it was fetched, and asks for a restart. The next gateway
  start switches to the new stores with one directory rename. The start asks the service
  nothing. A stage older than 24 hours is discarded.
- **Terminal.** `kirocrew setup --restore-memory <new home name>` builds a separate new
  data home from a chosen instance.

A home that already holds memory, was loaded before, is a Shared Crew or uses a memory
provider is refused. A snapshot with a row the loader cannot rebuild is refused whole.
The load is a copy taken at confirmation. Later changes in the source, deletions included,
do not reach the loaded Crew, which registers as its own instance and uploads its own
copy.

The load is refused on a host that cannot publish a restored home (anything but Linux and
macOS today), and both entry points say so before they list anything.

### 5.5 Which account

A home is bound to one owner. Before any item is uploaded Crew registers the instance and
stores the owner proof the service derives from the sign-in. Every later pass requires
the same proof. A sign-in is identified by the vault's sign-in generation, the endpoint and
the identity provider, profile and token type, never by the access token, so a renewed
token continues and another account is refused with nothing sent.

That protection is for an instance that has an owner. A registration that never finished
has none, and items are sent only after the owner proof, so nothing was uploaded under its
ID. When the sign-in changed before the registration finished (a sign-out and sign-in, the
same person's included), the next round discards that record and registers a new instance
ID under the current sign-in. The old ID is never reused, never finished under another
identity and never sent again.

## 6. Security and privacy

- **What leaves the machine.** Saved memory text, redacted of credentials, to the signed-in
  person's own Kiro account. Nothing else, and nothing when either local control is off.
- **Who can start a load.** Only the machine owner's own browser session or interactive
  terminal. Agents, apps, relayed panes, Shared Crew teammates and workload identities are
  refused before anything is read. No route takes a file, a URL or a token.
- **The sync state** (which local item pairs with which cloud record) decides what a
  listed removal deletes, so it is read-only in every sandbox mode and withheld from a
  foreign harness.
- **The staged load** sits in a directory the sandbox hides from confined agents. An agent
  that runs without the sandbox can already read the whole home, so no launch is refused
  because a load exists.
- **Policy.** `capabilities.memory_cloud_sync` is read from the trust-root policy file,
  which the agent can neither read nor rewrite.

## 7. Migration plan

| Phase | Content | Exit criteria |
|---|---|---|
| 1 | This RFC accepted, with the default decided ([§12](#12-open-questions) Q1) | A maintainer's approval of the pull request that carries this document, or a recorded override on #56249 |
| 2 | #56249: upload, the two local controls, deletion from Kiro Files, the one-time load | With `memory.cloud_sync_enabled` false, or the policy row off, a round and the first-run list send no request (asserted in tests). Every uploaded kind is deleted and loaded back in one round-trip test. A gateway start with a staged load makes no service call. |
| 3 | User documentation and the Kiro Files side say what Crew uploads and how to turn it off | The setting and the policy row are documented where a person and an administrator look |

Phase 2 is blocked on phase 1.

## 8. Backward compatibility

- A home that never signs in, or has either control off, behaves as on main.
- The local stores, their formats and every recall path are unchanged by the upload.
- A load moves the home's memory under a new directory selected at gateway start. Readers
  outside the gateway that know the old layout (the desktop shell's port lookup, the
  container entrypoint, the Helm seed, `scripts/sync-to-remote.sh`) are updated in #56249
  to follow it or to refuse it. This layout change is a one-way door for a home that
  loads.
- An LTS build does not upload until a policy turns the row on.

## 9. Alternatives considered

**Off by default (opt-in).** No memory leaves a machine unless the owner asks. Rejected as
the proposal, for the reason in §5.2, but it is the alternative a maintainer may choose;
the setting's default is one line.

**No local control, only the account's switch.** One switch to explain. Rejected: a
person may want Kiro memory sync for the IDE and not for one Crew, and an administrator
needs a control the app cannot lift.

**Two-way sync.** One memory on every machine. Rejected for now: it needs conflict rules
and makes recall depend on what another machine wrote.

**Load by merging into live stores.** No restart. Rejected: a failure halfway leaves a
mixed home. A complete set built beside the live one and switched by one rename has one
commit point.

**Reuse the engine's memory store.** Crew's rows carry fields the engine's store has no
place for (provenance, validity, scopes per crewmate), and that store is the subject of a
different accepted RFC.

## 10. Measurements

None yet against a live service. #56249 exercises the wire shapes against fakes and a
local stand-in for the service. A signed-in run against the deployed service is a
precondition for phase 2's merge and its result belongs here.

## 11. What this RFC does not decide

Retention in the account, quotas, and what Kiro Files shows for these records are the
Kiro service's decisions.

## 12. Open questions

1. **May the upload be on by default?** The proposal is on, with the three controls in
   §5.2. The alternative is off until the owner turns it on. Only a maintainer can decide
   this.
2. **Is LTS-off the right baseline?** The proposal keeps an LTS build from uploading until
   a remote policy names the row.
3. **A sign-in changed before the first registration finished.** The home starts a new
   registration with a new instance ID (§5.5). If the first sign-in had already written its
   registry record, that record stays in that account as an instance with no memory. Should
   Crew try to remove it, or is deleting it in Kiro Files enough?
4. **The 24-hour limit on a staged load.** Long enough for "restart tonight", short enough
   that a copy does not go stale unseen. Is another bound wanted?
5. **Edits in Kiro Files.** Out of scope here. Is read-only display enough for the first
   version?
