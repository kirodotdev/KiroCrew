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
take. The main baseline is `8e56740fae`. The design below describes #56249 as implemented
at `d3dfc07267`.

## 1. Summary

Crew keeps what it learns in local stores under the data home: lessons, facts and
preferences, episodes, two Markdown documents and dated history, in one Global store and
one private store per crewmate. Today that memory exists on one machine. A person who
installs Crew on a second machine, or replaces a machine, starts with nothing.

This RFC proposes five things:

1. **Upload.** A background pass copies the saved memory of a personal Crew to the
   signed-in person's Kiro account, through the Kiro memory service. Kiro Files shows it.
   Crew keeps reading and writing its local stores exactly as before; nothing reads the
   cloud during a chat.
2. **The default and the controls.** The upload is on by default for a signed-in account
   whose own Kiro memory sync is on. Two controls on the machine turn it off: a setting
   of the owner (`memory.cloud_sync_enabled`) and a row an administrator sets in
   `security_policy.json` (`capabilities.memory_cloud_sync`). When either is off, Crew sends
   and fetches no memory.
3. **Deletion from Kiro Files.** One change comes down: a memory the person deletes in
   Kiro Files is deleted in the Crew it came from, on that Crew's next pass.
4. **Deletion on removal.** Removing a Crew from another Crew's list asks whether to delete
   that Crew's memory from the account. Keeping it is the default.
5. **One-time load.** When provisioning a new personal EC2 Crew, the owner can import one
   same-account snapshot into its fresh stores. The owner's terminal can instead restore
   a separate sibling home. Neither path changes the source or links the copies.

The questions for a maintainer are in [§12](#12-open-questions): whether the upload may be
on by default and with which controls, and whether the deletion on removal is acceptable.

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
a terminal, and either both machines reachable at once (a direct copy) or an export or
archive the person saved beforehand: `kirocrew memory import <file>` reads a local file and
does not need the source machine. A machine lost or wiped with no saved copy takes its
memory with it.

The person also cannot see, outside Crew, what Crew has saved about them, or remove an
item without opening the Crew that holds it.

## 3. Goals

1. A signed-in person's Crew memory is kept in their own Kiro account, where Kiro Files
   lists it.
2. The person, and an administrator, can each turn this off on the machine, and off means
   no memory is sent.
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
instance, plus one registry record per instance (id, name, host name, Crew version, last
sync). An imported copy gets its own ID, distinct from the source and from any empty
registration made during EC2 provisioning (§12).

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
| `memory.cloud_sync_enabled` | the owner: Settings → Memory, `kirocrew config set`, or `config.json` | on | a sync pass or a load makes no registration, upload, listing or download request. The delete in §5.4 is still allowed: it reads the registration, lists the instance's record ids and deletes those records, and sends no memory |
| `capabilities.memory_cloud_sync` in `security_policy.json` | an administrator | permitted when no policy names it; **off in an LTS build** until the organization's remote policy turns the row on | no request of this feature at all, the delete in §5.4 included, and the owner's setting cannot be switched on from the dashboard or `kirocrew config set` |
| the account's and organization's memory sync | the person or their organization, in Kiro | Kiro's own | the service refuses each request; Crew retries hourly |

A configuration file that cannot be read is treated as off, because the loader would
otherwise serve the default. A policy that cannot be evaluated is treated as forbidding.
A refusal by the policy is written to the security event log.

When any of the three is off, no memory is sent and nothing is fetched, a deletion made in
Kiro Files included. The one request that can still leave the machine is the §5.4 delete,
which the owner's setting does not block; the policy does block it.
Turning a control off deletes nothing in this first release. The records
the account already holds stay until the person deletes them in Kiro Files. The snapshot
file the service built from them for a load (§5.5) stays in the service's storage. A Crew
with a local control off does not ask for it, and with the account's memory sync off the
service refuses its download. Cleanup when the Kiro account itself is deleted is not built
(§11).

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

Deleting an item locally deletes its cloud record only when the store holds the row's
tombstone. A missing file or an emptied document is not treated as proof of a deletion.
A pass that would send up deletions for at least 20 records and more than half of what it
has uploaded holds those deletions and logs a warning. The hold covers deletions a pass
sends up. It does not cover deletions it takes down from the account.

### 5.4 Deleting a Crew's memory when the Crew is removed

In **Settings → Remote Crew**, Remove on a Crew's row asks what to do with that Crew's
memory in the Kiro account. (A Crew this gateway launched has Delete in place of Remove,
and Delete does not ask.)

- **Keep its memory in my Kiro account** is the default and changes nothing.
- **Delete its memory from my Kiro account** deletes the memory records of that Crew's
  instance namespace, then removes the row. The registration is not touched, so the
  instance stays listed in Kiro Files, with no memory.

The removed Crew does the deleting. The gateway asks it, over the connection it already
has, for one bounded step at a time. The Crew deletes with its own sign-in, for the instance
its own home registered, after the service confirms that sign-in as the instance's owner.
No credential and no memory crosses between the two machines. Both ends serve only the
machine owner's own dashboard session.

A Crew that cannot be reached, is not signed in, or whose administrator policy forbids
account memory deletes nothing. The row stays listed and says which it was, whether nothing
or only part was deleted, and that the rest can be deleted in Kiro Files. The choice goes
back to Keep. The owner's setting does not block the delete: an owner who turned the upload
off may still delete the copy the account holds. With that setting off the removed Crew
runs no pass, so its local memory stays until the setting is turned on again; the first
pass then applies the deletions described next.

**What it does to the removed Crew.** Remove does not stop that Crew, and the delete changes
nothing on its machine. Its next pass reads these records as deleted in the account and
deletes the local memory paired with each one, by the rule in §5.3. The hold on mass
deletions does not apply, because these are deletions taken down. So Delete removes the
memory from the account and, on a Crew that keeps running, from that Crew's own stores as
well. The choice says so before the owner confirms. Whether this is acceptable is
[§12](#12-open-questions) Q5.

### 5.5 The one-time load into a new home

- **New EC2 Crew.** In **Settings → Remote Crew → Add Crew → Set up a new Crew**, the owner
  can choose one source before provisioning. Leaving the selection empty gives an ordinary
  launch with no import step. The signed-in personal Crew running the wizard (the parent)
  lists its account's sources if its setting and policy allow it; its own stores need not
  be empty. It verifies the selection and sends the source ID and service-verified owner
  binding to the new instance, never credentials.
- **Terminal.** On Linux or macOS, `kirocrew setup --restore-memory <new home name>` uses
  the owner's existing personal sign-in and publishes a complete, separate sibling data
  home under an unused name. It does not replace the current home.

The wizard offers import only for a newly provisioned personal Linux EC2 Crew using the
built-in launch flow with sign-in. It cannot target a reused instance, a non-EC2 launch
or one that skips sign-in. A launch that carries a source does not seed the ordinary first
crewmate on the new instance: the imported roster supplies the crewmates. The launch card
shows a fifth step, **Import memory into the new Crew**, which cannot be cancelled while it
runs. After the new service signs in and connects, the launch job stops it through SSM.
The worker locks the home, checks its own setting and policy, and verifies the source
owner with the destination's own sign-in. It must find fresh native stores, not existing
memory, a prior import or a replacement provider.

In a private temporary sibling the worker rebuilds the snapshot and verifies that the
source has not changed. It refuses the whole snapshot if any row cannot be rebuilt. It
installs the validated memory in place and merges the roster into the destination's
`config.json`, preserving its installed engine, admission policy, credentials and other
non-roster settings. Success requires a verified private receipt and an active service
after restart. An import that fails or cannot be confirmed fails the launch, and the card
tells the owner to delete the new Crew and set up another (§9). If sign-in on the new Crew
does not complete during setup, the launch fails with nothing imported. There is no import
from a running home's onboarding, manual restart prompt or later activation step.

Both entry points need a Builder ID, IAM Identity Center or external identity provider
sign-in whose Kiro profile is in `us-east-1`. Under a Google or GitHub sign-in Crew lists no
source and loads nothing; the upload has no such check. A snapshot may hold at most 64 MiB,
20,000 rows and 128 private stores, and one past a limit is refused whole.

Both entry points leave the source untouched. The destination registers and uploads under
its own ID. Later source edits and deletions do not propagate to it.

### 5.6 Which account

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

- **What leaves the machine.** The account receives redacted memory and the instance
  registry information in §5.1. When either local control is off, that Crew sends no
  memory. Under the policy it sends no memory-service request at all; a policy denial can
  still write a local security event.
- **Who can start a load.** The owner's authenticated browser on the parent chooses a
  source, not a destination path or credential. Only the new instance's worker can install
  that selection. The separate CLI restore requires the owner's interactive terminal.
  Neither entry point is available to agents, Shared Crew teammates or workload identities.
- **Who can delete on removal.** The owner's authenticated browser on the gateway that
  lists the Crew. The request names a Crew of that list and nothing else; the Crew can
  delete only the namespace of its own registration (§5.4).
- **The sync state** (which local item pairs with which cloud record) decides what a
  listed removal deletes. #56249 adds it as the crew-home leaf `memory_cloud_sync` with the
  `READONLY` disposition (`_CREW_READONLY_LEAVES` in `src/kiro_crew/sandbox_leaves.py`):
  read-only in every sandbox mode. It is also withheld from a foreign harness
  (`_CREW_CHILD_WITHHELD_LEAVES`).
- **During installation.** Only the worker uses the private scratch sibling; it is removed
  on exit. There is no persistent staging directory to hide. The gateway and sandboxed
  agents read the normal top-level config and native stores under the existing sandbox policy.
- **Policy.** `capabilities.memory_cloud_sync` is read from the trust-root policy file
  `security_policy.json`, a `READONLY` crew-home leaf: a sandboxed agent process can read
  it, by design, and cannot rewrite it or raise its ceiling. The row is not confidential.

## 7. Migration plan

| Phase | Content | Exit criteria |
|---|---|---|
| 1 | This RFC accepted, with the default decided ([§12](#12-open-questions) Q1) | A maintainer's approval of the pull request that carries this document, or a recorded override on #56249 |
| 2 | #56249: upload, local controls, deletion, deletion on removal and one-time load | Verify that either local control can prevent memory requests, and that under the policy a removal deletes nothing and says so. Reject a foreign source and fail a selected import if the destination refuses it. Check each uploaded kind round-trips and deletes correctly. On a fresh EC2 launch, read Global and private memory through the native stores, check the sandbox sees the imported roster, and verify the first sync uploads under a different ID without changing the source. Also launch without a selection. |
| 3 | User documentation and the Kiro Files side say what Crew uploads and how to turn it off | The setting and the policy row are documented where a person and an administrator look |

Phase 2 is blocked on phase 1.

## 8. Backward compatibility

- A home with no personal sign-in or with either local control off sends no memory.
- Upload adds a protected sync ledger. Store formats, recall, backup and deployment paths
  stay the same. Launch import writes to the native store paths and top-level `config.json`;
  there is no generation directory to select at gateway startup. The desktop port lookup,
  container entrypoint, Helm seed and `scripts/sync-to-remote.sh` need no changes.
- An LTS build does not upload until the organization's remote policy turns the row on.

## 9. Alternatives considered

**Off by default (opt-in).** No memory leaves a machine unless the owner asks. Rejected as
the proposal, for the reason in §5.2, but it is the alternative a maintainer may choose;
the setting's default is one line.

**No local control, only the account's switch.** One switch to explain. Rejected: a
person may want Kiro memory sync for the IDE and not for one Crew, and an administrator
needs a control the app cannot lift.

**Two-way sync.** One memory on every machine. Rejected for now: it needs conflict rules
and makes recall depend on what another machine wrote.

**Merge into a running or used home.** Rejected: a partial merge could damage memory the
owner still needs. The EC2 worker replaces only fresh, stopped stores. Installation there
is not atomic: a failure can leave a partial copy. If import fails or cannot be confirmed,
the launch fails. The owner deletes that instance and launches a new one; the job never
resumes or repairs the import. The CLI instead publishes a complete sibling home.

**Reuse the engine's memory store.** Crew's rows carry fields the engine's store has no
place for (provenance, validity, scopes per crewmate), and that store is the subject of a
different accepted RFC.

## 10. Measurements

None yet against a live service. #56249 exercises the wire shapes against fakes and a
local stand-in for the service. A signed-in run against the deployed service is a
precondition for phase 2's merge and its result belongs here.

## 11. What this RFC does not decide

Retention in the account, quotas, and what Kiro Files shows for these records are the
Kiro service's decisions. So is cleanup of these records and snapshot files when a Kiro
account is deleted: it is not built, and the service team tracks it.

## 12. Open questions

1. **May the upload be on by default?** The proposal is on, with the three controls in
   §5.2. The alternative is off until the owner turns it on. Only a maintainer can decide
   this.
2. **Is LTS-off the right baseline?** The proposal keeps an LTS build from uploading until
   the organization's remote policy turns the row on.
3. **Should Crew clean up empty registrations?** If sign-in changes during the first
   registration (§5.6), an empty registry record may remain in the first account. A new
   EC2 Crew can also register before import and leave an empty record when it adopts its
   new destination ID. Should Crew remove these records, or is deletion in Kiro Files enough?
4. **Edits in Kiro Files.** Out of scope here. Is read-only display enough for the first
   version?
5. **Is the deletion on removal acceptable?** Delete on Remove (§5.4) is applied by the
   removed Crew as deletions made in the account, so a Crew that keeps running also deletes
   that memory from its own stores at its next pass. The proposal accepts this and warns
   the owner at the choice. The alternative is a delete the removed Crew does not apply
   locally, which needs a rule §5.3 does not have.
