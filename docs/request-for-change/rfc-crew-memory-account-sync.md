---
title: Crew's own memory is copied to the Kiro account and can be loaded once into a new Crew
summary: "Nothing of it is on main; it changes no code. Proposes copying Crew's built-in memory stores to the person's Kiro account (off by default; the owner turns it on with `memory.cloud_sync_enabled`, and `capabilities.memory_cloud_sync` can forbid it), deleting the account copy from Kiro Files or when a Crew is removed without changing local memory, and a one-time load into a new home; the implementation is open as [#56249](https://github.com/kirodotdev/KiroCrew/pull/56249)."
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

**Status:** draft. Nothing of it is on main; it changes no code. Implementation PR #56249
is still open and is being changed to match this RFC. A maintainer has not accepted the
document. A maintainer decided all questions (Q1–Q8) in [§12](#12-open-questions): the upload
is off by default (Q1, 2026-12-23), and on 2026-12-27 that in this first stage a delete
in the cloud does not touch local memory (Q5, replacing the ruling of 2026-12-23), that an
LTS build does not upload until the organization's policy allows it (Q2), that
registrations are not cleaned up in the first version (Q3) and that Kiro Files shows the
records read-only (Q4), and on 2026-12-28 that a record deleted in Kiro Files is not
uploaded again even after a later edit (Q6) and that a large local delete is held before
it uploads (Q7). On 2026-12-29 the maintainer decided Q8: before destroying a launched Crew,
ask Keep/Delete and wait for any selected account erase to finish. If the erase stops,
Delete stays selected. The main baseline is `8e56740fae`.

## 1. Summary

Crew keeps what it learns in local stores under the data home: lessons, facts and
preferences, episodes, two Markdown documents and dated history, in one Global store and
one private store per crewmate. Today that memory exists on one machine. A new Crew, on a
second machine or a replacement, starts with nothing.

This RFC proposes five things:

1. **Upload.** When its owner turns it on, a background pass copies the saved memory of a
   personal Crew to the signed-in person's Kiro account, through the Kiro memory service.
   Kiro Files shows it.
   Crew keeps reading and writing its local stores exactly as before; nothing reads the
   cloud during a chat.
2. **The default and the controls.** The upload is off by default. The owner turns it on
   with a setting (`memory.cloud_sync_enabled`), and an administrator can forbid it with a
   row in `security_policy.json` (`capabilities.memory_cloud_sync`). When either is off,
   Crew sends no memory and runs no sync. With only the owner's setting off, two
   requests can still run: the one load the owner chose when creating a new Crew (§5.5)
   and the delete on removal (§5.4). The administrator policy blocks both (§5.2).
3. **Deletion from Kiro Files.** A memory the person deletes in Kiro Files is deleted in
   the account only. The Crew it came from keeps its local copy and does not upload that
   record again.
4. **Removal and destruction.** Remove asks whether to keep the Crew's account memory
   (the default) or delete it. The Crew keeps running with its local memory. For a Crew
   this gateway launched, Delete offers the same account choice (§5.4) before destroying
   the Crew and its machine, taking its local memory with them.
5. **One-time load.** When provisioning a new personal EC2 Crew, the owner can import one
   same-account snapshot into its fresh stores. The owner's terminal can instead restore
   a separate sibling home. Neither path changes the source or links the copies. An
   existing home cannot load (§5.7).

In this first stage nothing in the account changes local memory: a cloud fault or a
migration cannot remove it. A maintainer decided that (Q5), that the upload is off by
default (Q1), the LTS baseline (Q2), that empty registrations stay (Q3) and that Kiro Files
shows the records read-only (Q4), that an item whose record was deleted in Kiro Files is
not sent again even after an edit (Q6) and that a large local delete is held before it
uploads (Q7). With Q8, all questions in [§12](#12-open-questions) are decided: launched-Crew
Delete asks Keep/Delete and waits for a selected erase to finish before teardown. If the
erase stops, Delete stays selected.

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

A person who sets up a new Crew, on a second machine or a replacement, expects it to know
what an earlier Crew learned. It does not, and nothing tells them how to bring it over.
This RFC answers that for a new Crew only, in the cases §5.7 lists; a Crew already
installed on a second machine is not one of them. The manual paths need
a terminal, and either both machines reachable at once (a direct copy) or an export or
archive the person saved beforehand: `kirocrew memory import <file>` reads a local file and
does not need the source machine. A machine lost or wiped with no saved copy takes its
memory with it.

The person also cannot see, outside Crew, what Crew has saved about them, or remove an
item without opening the Crew that holds it.

## 3. Goals

1. A signed-in person's Crew memory is kept in their own Kiro account, where Kiro Files
   lists it.
2. No memory is sent until the owner turns this on. The owner can turn it off again and an
   administrator can forbid it, on the machine, and off means no memory is sent.
3. The person can delete the account's copy of a memory in Kiro Files, and the Crew it
   came from does not send it again.
4. A new Crew can start with the memory of an earlier Crew of the same account.
5. Crew's behaviour in a chat does not depend on the network: recall, injection and writes
   stay local.

## 4. Non-goals

| Not in this RFC | Why |
|---|---|
| Two-way sync, or one memory shared live by several Crews | Each Crew stays the only writer of its own stores. Merging edits from several machines needs conflict rules this RFC does not design. |
| Reading the cloud during a chat | Recall must not depend on the network or the service. |
| A change made in Kiro Files changing local memory | In this first stage local memory is changed only on its own machine, so a cloud fault or a migration cannot remove it. A delete in Kiro Files removes the account copy only (§5.3). An edit there has no defined meaning for a local row with its own provenance and validity. Deleting local memory from the cloud can be considered again when the feature leaves this stage. |
| Loading into a Crew that already holds memory | A load into an empty home needs no merge. A merge needs its own decision. |
| Undoing "not uploaded again" for a record deleted in Kiro Files | The item that record was paired with is not sent again, edited or not, and no Crew action lifts that (§5.3). How a person could undo it is follow-up work, which the maintainer asked to have recorded ([decision](https://github.com/kirodotdev/KiroCrew/pull/56454#issuecomment-8167956544)). |
| Merging instances, or a delete that reaches every instance | Each instance is a separate copy (§5.7). A delete across instances is future work. |
| A Shared Crew | Its stores hold several people's memory and the sign-in is one person's. |
| A store a memory provider replaces | The provider owns that memory. |
| Sessions, transcripts, embeddings, indexes, review proposals | Not saved memory. Issue #23020 also asks for sessions; this RFC covers memory only. |
| Kiro engine memories | Covered by `rfc-kiro-memory-source.md`. Crew's records live in their own namespaces, so Kiro's agents do not read them. |
| A complete backup of a Crew home | Credentials, agent settings and named V1 stores are not copied. |

## 5. Design

### 5.1 What is uploaded

One cloud namespace per Crew instance (`CREW-<instance id>`), holding every store of that
instance, plus one registry record per instance (id, name, host name, Crew version, last
sync). An imported copy gets its own ID, distinct from the source.

A kind of item is uploaded only when a load can rebuild it in a new home.

| Kind | Uploaded |
|---|---|
| Lessons (rules and findings) in the index | yes |
| Facts and preferences in the built-in key namespaces | yes |
| Episodes that carry their recall-validity record | yes |
| The two Markdown documents (`preferences`, `projects`), Global and per crewmate, when they hold something | yes |
| History days | yes |
| Lessons that exist only in the legacy lessons file | no: a loaded home has no such file |
| Facts under a key namespace the home's own configuration adds | no: the load does not copy that configuration |

Every item sent has credentials and exfiltration URLs redacted. The local item keeps its
text. An item whose id holds a credential, or one past the service's size bounds, is held
and not sent: none is sent renamed or shortened.

### 5.2 The default, and the three controls

The upload is off until the owner turns it on. It runs when all of these allow it. The
first two are read on the machine before any request is signed; the third is applied by
the Kiro service.

| Control | Who sets it | Default | Off means |
|---|---|---|---|
| `memory.cloud_sync_enabled` | the owner: Settings → Memory, `kirocrew config set`, or `config.json` | **off** | a sync pass, a source listing or a terminal restore makes no registration, upload, listing or download request. Two things do not ask this setting. The delete in §5.4 reads the registration, lists the instance's record ids and deletes those records, and sends no memory. The one load a new Crew takes at creation was chosen by its owner in the wizard (§5.5) |
| `capabilities.memory_cloud_sync` in `security_policy.json` | an administrator | permitted when no policy names it; **off in an LTS build** until the organization's remote policy turns the row on | no request of this feature at all, the delete in §5.4 included, and the owner's setting cannot be switched on from the dashboard or `kirocrew config set` |
| the account's and organization's memory sync | the person or their organization, in Kiro | Kiro's own | the service refuses each request; Crew retries hourly |

A configuration file that cannot be read is treated as off. A policy that cannot be
evaluated is treated as forbidding.
A refusal by the policy is written to the security event log.

When any of the three is off, no memory is sent and no sync pass asks the account for
anything, the list of records deleted in Kiro Files included. Two requests can still leave a machine whose
setting is off: the §5.4 delete, and the one load its owner chose when creating it
(§5.5). The policy blocks both.
Turning a control off deletes nothing in this first release. The records
the account already holds stay until the person deletes them in Kiro Files. The snapshot
file the service built from them for a load (§5.5) stays in the service's storage. Under
the policy no Crew asks for it. With the owner's setting off the only request for it is
the creation load of §5.5. With the account's memory sync off the service refuses its
download. Cleanup when the Kiro account itself is deleted is not built
(§11).

**Why off by default.** A maintainer decided it ([§12](#12-open-questions) Q1). Memory
text leaves the machine, and the redaction in §5.1 removes credentials and exfiltration
URLs only: names, logins, internal channel ids and review details in lessons and episodes
are sent as they are. A person should choose that. The rule is that no memory is sent or
fetched unless the owner's setting is on or the owner chose a source in the creation
wizard (§5.5). The cost: a person who never turned it on has nothing to load on the day a
machine is lost, and an upgraded home uploads nothing until its owner acts.

### 5.3 Deletion from Kiro Files

A memory the person deletes in Kiro Files is deleted in the account only. Local memory is
not changed: the Crew it came from keeps its local copy and goes on using it. The owner
can always remove their cloud data this way. A maintainer decided this
([§12](#12-open-questions) Q5).

Each pass asks the service which records were removed since its last cursor. For each one
it notes in its sync state that the account removed the record. It deletes, clears and
rewrites nothing in the local stores.

The Crew does not upload that record again. The note stays with the local item the record
was paired with, and a pass sends no item that carries one. In this first stage that also
holds for an item the owner or Crew edits afterwards and for one saved again under the
same id: no pass sends it, and no Crew action lifts the note. A maintainer decided this
([§12](#12-open-questions) Q6). A way for a person to undo it, so that such an item is
sent again, is follow-up work (§4).

A record that is merely missing from a listing is not taken as deleted: the pass asks for
it by id, and only a record the service answers as deleted is noted. A record sent before
whose put the service now refuses as deleted is noted the same way.

A delete in Kiro Files removes one record of one instance's namespace. A memory that was
loaded into another Crew is a separate record in that Crew's namespace, and it stays
there. Removing a memory from the account for every Crew means deleting it in each
instance. A delete across instances is future work, not part of this RFC (§5.7).

In the other direction, deleting an item locally deletes its cloud record only when the
store holds the row's tombstone. A missing file or an emptied document is not treated as
proof of a deletion. A pass that would delete 20 or more records in the account, and more
than half of what it has sent, holds those deletions and logs a warning: a store that was
replaced or restored looks like that. The account keeps the records, and a later pass
sends the deletions once they are under those bounds. A maintainer decided that this
hold stays ([§12](#12-open-questions) Q7). There is no owner action for these yet; that
is a limit of #56249.

**No hold on removals taken down.** An earlier revision of this RFC deleted the local item
paired with a removed record and held 20 or more such removals for the owner's action in
**Settings → Memory**. A removal now changes no local memory, so there is nothing to
hold: that rule, the held batch and its action are not part of this stage. Deleting local
memory from the cloud can be considered again when the feature leaves this stage.

### 5.4 Deleting a Crew's memory when the Crew is removed

In **Settings → Remote Crew**, Remove on a Crew's row asks what to do with that Crew's
memory in the Kiro account. For a Crew this gateway launched, Delete
asks the same question before teardown:

- **Keep its memory in my Kiro account** is the default and leaves the account records alone.
- **Delete its memory from my Kiro account** deletes the memory records of that Crew's
  instance namespace. The registration stays listed in Kiro Files, with no memory.

The Crew does the account erase. The gateway asks it, over the connection it already
has, for one bounded step at a time. The Crew deletes with its own sign-in, for the instance
its own home registered, after the service confirms that sign-in as the instance's owner.
No credential and no memory crosses between the two machines. Both ends serve only the
machine owner's own dashboard session.

A Crew that cannot be reached, is not signed in, or whose administrator policy forbids
account memory deletes nothing. The row stays listed and says which it was, whether nothing
or only part was deleted, and that the rest can be deleted in Kiro Files. Delete
stays selected so the owner can retry. To proceed without finishing the erase,
the owner must explicitly choose Keep.
The owner's setting does not block the delete: an owner who turned the upload off may
still delete the copy the account holds.

**Remove.** The gateway removes the Remote Crew row. The Crew keeps running with its
local memory. Choosing Delete erases only the account records. A maintainer decided this
([§12](#12-open-questions) Q5). If that
Crew's upload is on, its next pass reads those records as removed in the account and, as
for any delete in Kiro Files (§5.3), does not upload them again. Memory it saves afterwards
as new items is uploaded as before, until its owner turns the upload off there. The choice
says before the owner confirms that the Crew keeps its memory on its own machine.

**Delete on a Crew this gateway launched.** Before confirmation, the dialog explains
that Delete destroys the Crew and its machine, so its local memory goes with it. The
choice only decides whether the account records are deleted first. With Keep, teardown
proceeds without an account erase. With Delete, the gateway waits for the erase to
finish before starting teardown. The Remote Crew row disappears after teardown succeeds.

### 5.5 The one-time load into a new home

- **New EC2 Crew.** In **Settings → Remote Crew → Add Crew → Set up a new Crew**, the owner
  can choose one source before provisioning. Leaving the selection empty gives an ordinary
  launch with no import step, and nothing is fetched. The signed-in personal Crew running
  the wizard (the parent) lists its account's sources only when its own setting is on and
  its policy permits. With the setting off the list is empty and the wizard says so. Its
  own stores need not be empty. It verifies the selection and sends the source ID and
  service-verified owner binding to the new instance, never credentials. Choosing a source
  is the owner's opt-in for that one load: the new Crew's worker asks only the security
  policy, and its own setting is neither asked nor changed. The selection reaches the
  worker only over the root-owned launch channel, so an agent on the new Crew cannot grant
  it. A Shared Crew and a workload identity still refuse. Afterward the new Crew's setting
  is still off, and it sends no memory until its owner turns sync on there.
- **Terminal.** On Linux or macOS, `kirocrew setup --restore-memory <new home name>` uses
  the owner's existing personal sign-in in a home whose setting is on, and publishes a
  complete, separate sibling data home under an unused name. It does not replace the
  current home; the owner starts Crew on the new one by pointing `KIROCREW_HOME` at it.

The wizard offers import only for a newly provisioned personal Linux EC2 Crew using the
built-in launch flow with sign-in. It cannot target a reused instance, a non-EC2 launch
or one that skips sign-in. A launch that carries a source does not seed the ordinary first
crewmate on the new instance: the imported roster supplies the crewmates. The launch card
shows a fifth step, **Import memory into the new Crew**, which cannot be cancelled while it
runs. After the new service signs in and connects, the launch job stops it through SSM.
The worker locks the home, checks its policy, and verifies the source owner with the
destination's own sign-in. It must find fresh native
stores, not existing memory, a prior import or a replacement provider.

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

Both entry points leave the source untouched. Once its setting is on, the destination
registers and uploads under its own ID. Later source edits and deletions do not propagate
to it (§5.7).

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
identity and never sent again. The empty registration it leaves is one of the copies §5.7
counts.

### 5.7 Several Crews on one account

Each instance has its own namespace and nothing merges (§4). What this RFC does and does
not give a person with more than one Crew:

- **A second machine.** Solved: a new personal EC2 Crew created from the wizard, and a new
  sibling home made by `kirocrew setup --restore-memory` on Linux or macOS (§5.5). Not
  solved: a Crew already installed on the second machine, desktop included, whose home
  cannot load; any load on Windows; and a load into a Crew that already holds memory. Such
  a Crew can turn the upload on and is then one more separate instance.
- **Copies pile up.** Every home that turns the setting on is an instance, and every load
  adds one, which uploads its copy again under its own ID. The same lesson is then stored
  once per instance that holds it. A sign-in change before the first registration finished
  leaves an empty registration (§5.6); a later one adds none. For each instance the
  account holds one registry record (its name, which is the host name by default; host
  name; Crew version; time of the last finished pass) and that instance's memory records.
  How Kiro Files lays these out is the service's (§11). Cleanup today is per instance:
  delete its memories in Kiro Files, or choose to erase its account records when using
  Remove on a connected Crew. Delete offers the same choice on a Crew this gateway
  launched (§5.4). An emptied instance stays listed in Kiro Files. No Crew
  action removes a registration; that is a limit of this RFC and follow-up work
  ([§12](#12-open-questions) Q3).
- **A delete reaches one instance's account copy.** A loaded memory is a separate record
  in each instance's namespace, so removing it from the account means deleting it in each
  (§5.3). No delete in the account changes any Crew's local memory.
- **Copies drift.** After a load, source and destination learn on their own. A later load
  uses the one source the owner picks at that time, as its snapshot was last published.
  The wizard lists each source by name and time of last sync. The terminal lists names and
  adds the instance ID when two are equal. Neither shows the host name separately, and
  nothing merges two sources.

## 6. Security and privacy

- **What leaves the machine.** No memory, until the owner turns the setting on. The account
  then receives memory with credentials and exfiltration URLs redacted, and names, logins,
  channel ids and other text as they are, plus the instance registry information in §5.1.
  When either local control is off, that Crew sends no memory. Under the policy it sends
  no memory-service request at all; a policy denial can still write a local security event.
- **Who can start a load.** The owner's authenticated browser on the parent chooses a
  source, not a destination path or credential. Only the new instance's worker can install
  that selection, and it accepts one only from the root-owned launch channel. The
  separate CLI restore requires the owner's interactive terminal.
  Neither entry point is available to agents, Shared Crew teammates or workload identities.
- **Who can delete on removal.** The owner's authenticated browser on the gateway that
  lists the Crew. The request names a Crew of that list and nothing else; the Crew can
  delete only the namespace of its own registration (§5.4).
- **The sync state** (which local item pairs with which cloud record) decides which cloud
  record a missing local item deletes and which local items are not sent again. It never
  causes a local item to be deleted. #56249 adds it as the crew-home leaf `memory_cloud_sync` with the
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
| 1 | This RFC accepted. The default is decided: off ([§12](#12-open-questions) Q1) | A maintainer's approval of the pull request that carries this document, or a recorded override on #56249 |
| 2 | #56249: upload, local controls, deletion of the account copy (from Kiro Files and on removal) and one-time load | Verify that a home whose owner never turned the setting on and chose no source at creation sends no memory request, that either local control stops the upload and every sync pass, that a pass holds mass deletions it would send up, and that under the policy a removal deletes nothing and says so. Verify that a record deleted in Kiro Files leaves every local store as it was and is not uploaded again, and that Delete on removal deletes account records only and leaves the removed Crew's stores as they were. Verify that on Remove, the Delete choice tells the owner before confirmation that the Crew keeps its memory on its own machine. Verify that launched-Crew Delete offers Keep/Delete, warns that teardown takes the local memory, and waits for a selected account erase before teardown. Verify that a stopped erase keeps the row and Delete selection until the owner retries or explicitly chooses Keep. Reject a foreign source and fail a selected import if the destination refuses it. Check each uploaded kind round-trips. On a fresh EC2 launch, read Global and private memory through the native stores, check the sandbox sees the imported roster, and verify the first sync uploads under a different ID without changing the source. Also launch without a selection. |
| 3 | User documentation and the Kiro Files side say what Crew uploads and how to turn it off | The setting and the policy row are documented where a person and an administrator look |

Phase 2 is blocked on phase 1.

## 8. Backward compatibility

- A home with no personal sign-in or with either local control off sends no memory. The
  setting is off by default, so an upgraded home sends nothing until its owner turns it on.
- Upload adds a protected sync ledger. Store formats, recall, backup and deployment paths
  stay the same. Launch import writes to the native store paths and top-level `config.json`;
  there is no generation directory to select at gateway startup. The desktop port lookup,
  container entrypoint, Helm seed and `scripts/sync-to-remote.sh` need no changes.
- An LTS build does not upload until the organization's remote policy turns the row on.

## 9. Alternatives considered

**On by default.** A new Crew could load from a first Crew that uploaded before the
person needed it, with no step to remember. It was the first proposal. Rejected by a
maintainer ([§12](#12-open-questions) Q1): the redaction removes credentials and
exfiltration URLs only, so names, logins, internal channel ids and review details would be
sent as they are for every signed-in person who had not turned something off.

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

1. **May the upload be on by default?** Decided: no. Maintainer bolichen97 ruled on
   2026-12-23, at `089d2c8c9d`, that the upload is off by default (opt-in) and
   `memory.cloud_sync_enabled` defaults to `false`
   ([ruling](https://github.com/kirodotdev/KiroCrew/pull/56454#issuecomment-7978287457)).
   The reason is in §5.2. The ruling decides this question and leaves the document `draft`.
2. **Is LTS-off the right baseline?** Decided: yes. Maintainer bolichen97 ruled on
   2026-12-27 that an LTS build does not upload until the organization's remote policy
   turns the row on ([ruling](https://github.com/kirodotdev/KiroCrew/pull/56454#issuecomment-8142577545)).
3. **Should Crew clean up empty registrations?** Decided: not in the first version.
   If sign-in changes during the first registration (§5.6), an empty registry record may
   remain in the first account, and Delete on Remove empties an instance without removing
   its registration (§5.4, §5.7). Maintainer bolichen97 ruled on 2026-12-27 that there is
   no registration cleanup in the first version ([ruling](https://github.com/kirodotdev/KiroCrew/pull/56454#issuecomment-8142577545)). It is follow-up work.
4. **Edits in Kiro Files.** Decided: read-only display in Kiro Files is enough for the
   first version. Maintainer bolichen97 ruled so on 2026-12-27 ([ruling](https://github.com/kirodotdev/KiroCrew/pull/56454#issuecomment-8142577545)). Delete
   in Kiro Files stays: it deletes the account copy only, so the owner can always remove
   their cloud data (§5.3).
5. **Does a delete in the cloud delete local memory?** Decided: no, not in the first
   stage, which the ruling calls phase 1. Maintainer bolichen97 ruled on 2026-12-27
   ([ruling](https://github.com/kirodotdev/KiroCrew/pull/56454#issuecomment-8142220824))
   that a delete in the cloud does not touch local memory. A memory deleted in Kiro Files is deleted in the
   account only, and the Crew keeps its local copy and does not upload that record again
   (§5.3). Delete on removal deletes the account records only, and the removed Crew keeps
   its local memory (§5.4). The rules for holding incoming mass deletions are therefore
   not needed in this stage. The reason given: the team agreed that local memory stays
   unchanged in the first stage, so a cloud fault or a migration cannot remove it;
   deleting local memory from the cloud can be considered again when the feature leaves
   that stage. This replaces the ruling of 2026-12-23 for option B
   ([earlier ruling](https://github.com/kirodotdev/KiroCrew/pull/56454#issuecomment-7987769917)),
   under which the removed Crew deleted its local memory on its next pass. The ruling
   decides this question and leaves the document `draft`.
6. **Is an item edited after its record was deleted in Kiro Files sent again?** Decided:
   no. Maintainer bolichen97 decided on 2026-12-28
   ([decision](https://github.com/kirodotdev/KiroCrew/pull/56454#issuecomment-8167956544))
   that a record deleted in Kiro Files is not uploaded again, even after a later edit: the
   local item that record was paired with is not sent again, edited or not, and no Crew
   action lifts that (§5.3). The decision asks that how a person could undo this be
   recorded as follow-up work; it is listed in §4 and is not designed here.
7. **Is a large local delete held before it uploads?** Decided: yes. Maintainer
   bolichen97 decided on 2026-12-28
   ([decision](https://github.com/kirodotdev/KiroCrew/pull/56454#issuecomment-8167956544))
   that a pass which would delete 20 or more records in the account, and more than half of
   what it has sent, holds those deletions (§5.3). The hold on removals taken down is a
   different rule and is not part of this stage (§5.3).
8. **What should §5.4 do on destruction and after a stopped erase?** Maintainer
   bolichen97 decided both points on 2026-12-29 ([ruling](https://github.com/kirodotdev/KiroCrew/pull/56454#issuecomment-8202411291)):
   - **Q8a:** Delete on a Crew this gateway launched asks whether to keep or delete its
     account records. If the owner selects Delete, the account erase must finish before
     the gateway destroys the Crew.
   - **Q8b:** If the erase stops partway, Delete stays selected for retry. The owner
     must explicitly choose Keep to proceed without finishing the erase.
