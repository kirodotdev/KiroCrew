---
title: Dictation vocabulary -- spell transcripts with a person's second-language terms, added by hand or optionally learned
summary: "Nothing built. Proposes a per-person list of second-language terms, added by hand with optional aliases, that every transcript is spelled against before it reaches the message box, on every speech provider. Learning terms from the person's typed messages is optional, off by default and not yet decided. Acceptance requested from a maintainer; the one default still open is question 3 in its section 10."
status: draft
author: CTTY, with Kiro Crew
created: 2026-12-20
last-audited: 2026-12-22
audited-at: b4f4e13e3e
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Dictation vocabulary

**Status:** draft. Nothing is built. Code read at main `b4f4e13e3e`; the
measurements in section 2 were taken at `bf58b1ff7d`. Acceptance is requested from
a maintainer for a hand-made list with alias correction (Phases 1 and 2). Learning
from typed messages (Phase 4) is optional, off by default and not yet decided. The
one default still open is `stt.vocabulary_correction` (section 10, question 3).
Where this document and the code differ, the code wins.

## 1. Summary

People who dictate in one language and drop in terms from another (Chinese with
English product and code terms is the case measured here) get those terms spelled
wrong: `Iceberg` arrives as `Aceberg`, `isberg` or `iceberg`, and `catalog` as
`Catapult`. The person already spells the same terms correctly every day, in the
messages they type.

This RFC proposes a per-person **dictation vocabulary**: a short list of
second-language terms, added by hand or, when the person turns learning on,
collected from their own typed messages, that every finished transcript is spelled
against before it reaches the message box. It works for every speech provider,
because it runs on the transcript, not in the recogniser. Nothing leaves the
machine.

Learning fixes less than the hand-made list does. It never stores a common English
word (section 5.1), so `catalog` and `commit` would not be learned however often
they are typed. Of the errors measured in section 2, learning fixes only the
spellings of `Iceberg`; each of the others needs an alias the person adds by hand,
or is not fixed here. Section 5.3 maps each measured error to what fixes it. The
hand-made list (Phases 1 and 2) is useful without learning, which is off by default
and never reads an Incognito or Temporary chat.

## 2. Motivation

### Current state

| What exists | Where | What it does for a mistranscribed term |
|---|---|---|
| Custom vocabulary | `stt.transcribe_vocabulary` (`SttConfig` in `src/kiro_crew/config/sections_stt.py`) | Helps the `transcribe` provider only. The person creates and maintains the list in their AWS account. |
| Mixed-language detection | `stt.transcribe_languages` | Picks a language per segment for the `transcribe` provider, streaming only. It does not spell a term inside a segment. |
| AI Cleanup | `stt.polish` (default off); `api_stt_polish` and `_polish_preserves_words` in `src/kiro_crew/dashboard/handlers/core_stt_speech.py` | Runs in the chat composer only. Fixes punctuation and case. A reply that changes a word is discarded by design, so it cannot turn `Aceberg` into `Iceberg`, and it does not know the person's terms. |
| Larger local model | `stt.model` = `large-v3-turbo` | Spells more terms right, but see the timings below. |
| Dictation note | `stt.dictation_note` | Tells the agent the message may hold transcription errors. The text the person sees and sends is unchanged. |

### What similar products do

Other agent workspaces with built-in dictation ship a dictionary, and the ones
read for this RFC agree on its shape:

| Part | Common practice |
|---|---|
| Source | Typed in by hand: a personal list and a per-project list. None learns from what the person types. |
| Entry | A term, and optionally what the recogniser hears instead (an alias). |
| Size | Capped, at 100 to 500 entries. |
| Recogniser | The terms are passed as hints where the engine takes them (a decoder prompt, a keyword list) and ignored where it does not. |
| Transcript | The finished text is corrected as well: a word that matches a term once case and joiners are ignored is respelled, an alias is replaced, and a near miss (same sound, small edit distance) is replaced unless it is a common English word. |
| Limit | Near-miss correction runs only on text that reads as English, so a term inside a sentence in another language is not corrected. |

So correction against a vocabulary is established practice, and section 5.3
follows it. What is open is the two things this RFC adds: learning the list from
typed messages, and correcting a second-language term inside a sentence written in
another script.

Every streamed transcript already passes one shared step before it leaves the
gateway: `_redacted` in `src/kiro_crew/dashboard/stt_stream_wire.py`, called from
`_make_handler` and `_drive_helper_session` (`dashboard/stt_stream.py`) and from
`_run_local_session` (`dashboard/stt_stream_local.py`). The clip route,
`api_stt_transcribe`, applies the same two redactors (`redact_exfiltration_urls`,
then `redact_credentials`) inline. There is no step at any of these sites that
knows the person's words.

### Measured

Four recordings by one speaker (7.6 s to 29.4 s, Mandarin with English terms),
decoded through `stt.transcribe_pcm` on a 16-core x86_64 host with no GPU, 8 decode
threads.

| Model | Wall time per clip | Second-language terms as transcribed |
|---|---|---|
| `base` | 1.4 s to 3.4 s | `isper` for "Iceberg", `靠面` for "commit", one whole mixed sentence returned as English |
| `large-v3-turbo` | 15 s to 41 s | `Aceberg` (4 times), `Catapult-Fanway` for "catalog 返回", `SPECT` for "spec" |

The model that spells best is slower than real time on a CPU-only host, and it
still misses the terms that matter most to this speaker. The same person had typed
these terms correctly in earlier chat messages: `Iceberg` appeared in 11 of their
254 typed mixed-language messages, `catalog` in 18, `commit` in 16.

A term the person types is not always a term learning would store. Section 5.1
leaves out common English words, and `catalog` and `commit` are common English
words. In one public list of the 10,000 most frequent English words
(`google-10000-english`, read only to check this argument; Phase 2 chooses its own
list), `catalog` is at rank 1,426, `commit` at 4,105 and `spec` at 6,331, and
`iceberg` is absent. So of the terms counted above, learning would store only
`Iceberg`. This RFC has no usage data beyond this one speaker's messages, so it
does not claim how many of a person's terms fall outside the common-word list.

## 3. Goals

- A term the person types often is spelled their way in a transcript, before the
  text reaches the message box, on every speech provider.
- With learning on, the list gains the terms the person types that are not common
  English words, without the person entering them. Every other term is added by
  hand.
- The person can see the list, remove a term for good, and add one by hand, with
  what the recogniser hears instead when a term never comes out close.
- A project can share its terms with everyone who dictates in it.
- No audio, transcript or vocabulary leaves the machine because of this feature.

## 4. Non-goals

- Changing what any recogniser hears. Biasing a decoder (a prompt for the local
  model, a provider-side vocabulary) is a separate, provider-specific change and
  can read this list later.
- Languages that share a script with the person's main language (Spanish with
  English terms). Section 5.1 detects a second language by script; a same-script
  pair needs a different detector and is left out.
- Correcting grammar, or any word that is not in the vocabulary.
- Voice memos from messaging channels. This covers dashboard dictation.

## 5. Design

### 5.1 What is collected

| Rule | Detail |
|---|---|
| Source | Messages a person sends from the dashboard. Never agent text, tool output, relayed or injected messages. |
| Private chats | Nothing is learned from an Incognito or Temporary chat. See "Private chats" below. |
| Typed only | A message that holds dictated words is skipped. `dictationProvenance.ts` (`website/src/chat-core/composer/`) already records that per composer in the browser (`isDictated`); every send route (composer send, pane send, steer, and a queued or restored send) would carry it to the gateway, which is new. The gateway trusts the flag as sent: a wrong flag can only add terms to the sender's own list. Without the flag, a mistranscribed term would be counted and then enforced. |
| Second language | A term is a run of Latin letters and digits (with inner `-`, `+`, `#`, `.`), in a message whose letters are mostly another script. A message written in Latin script contributes nothing. |
| Left out | Code spans and fenced code, URLs, paths, pasted blocks, option-chip sends, terms of one character, terms over 40 characters, and terms that are a common English word in any case (the filter in section 5.3). |
| Never a secret | The collector runs the full credential scan on the message before it reads a term, whatever the credential-redaction setting is, and a term that looks like a key (long hex or base64) is dropped. See "Credential scan" below. |
| Counting | A term's `score` gains 1 for each message it appears in, and is halved every 30 days. |
| Active | A term is used for correction while its `score` is 3 or more. A learned term whose `score` falls below 0.5 is deleted. |
| Size | The 200 highest-scoring terms are kept. |
| Spelling | The form the person typed most often (`Iceberg`, `PR`, `iceberg-rust`). |

**Private chats.** Nothing is learned from an Incognito or Temporary chat: a
message typed there adds no term and changes no `score` or `last_seen`. A dashboard
chat carries a `memory_mode` of `persistent`, `incognito` or `temporary`
(`MEMORY_MODES` in `src/kiro_crew/execution_context.py`), and the gateway already
reads it from the chat's slot when it builds a turn (`_apply_incognito_prefix` in
`src/kiro_crew/dashboard/chat_utils_slots.py`). The two private modes already
withhold learning from the chat. `src/kiro_crew/docs/memory-and-learning.md` says:
"What the two restricted modes withhold is learning FROM the chat: nothing in it is
consolidated into memory, no lesson is written". The collector follows the same
rule and fails closed: it reads a message only when the chat's mode is
`persistent`, so a mode it cannot read counts as private. It reads the slot's
current mode at send time, because a chat can be made more private while it is
open (`tighten_live_slot_memory_mode` in the same file); from that send on, the
chat adds nothing. Correction is not learning. It still runs on dictation into a
private chat, where it reads the list and stores nothing.

**Credential scan.** The collector calls `redact_credentials`
(`src/kiro_crew/security/redaction.py`) inside `always_scan()`
(`src/kiro_crew/security/redaction_switch.py`) and reads terms only from the
redacted text. It does not follow the owner's credential-redaction setting. That
setting is off by default (`DEFAULT_REDACTION_ENABLED = False` in the same module),
and while it is off `redact_credentials` can return its input unchanged inside the
output seams that `src/kiro_crew/redaction_seams.py` lists. The chat turn is one of
them (the guard around `_run_chat` in `src/kiro_crew/dashboard/chat_runner.py`
opens the `chat` seam for the whole turn), so a collector called from the send path
could otherwise store part of a credential as a term. `always_scan` is the existing
scope that runs the pass in full inside a seam. The collector's module joins
`ALWAYS_REDACTED_SITES` in `redaction_seams.py`, which
`test/test_redaction_one_setting.py` checks against the source. Section 6 lists the
test, run with redaction off.

### 5.2 Where it is stored

One JSON file per person at `<data home>/stt-vocabulary/<person key>.json`, written
by the gateway with mode `0600`. The person is the authenticated dashboard caller
(`request["user"]`), for both learning and correction: the dictation socket
`/api/ws/stt` and `POST /api/stt/transcribe` carry no chat session today, and the
caller is the only identity both routes have. In a Shared Crew each teammate has
their own file. The person key is a hash of the caller identity, so a file name
reveals no alias or email.

A removed term goes to a blocked list in the same file so collection does not bring
it back. The blocked list stores a salted SHA-256 of the lower-cased term (the salt
is random per file), not the term, so a term removed because it is sensitive does
not stay on disk in plain text. Clear all empties both the terms and the blocked
list.

| Field | Meaning |
|---|---|
| `term` | The spelling to use. |
| `heard_as` | Optional, added by hand only: what the recogniser writes instead, such as `靠面` for `commit`. An alias may be in any script and is at least 2 characters long. |
| `source` | `learned` or `added`. A term the person added is never dropped by the size cap or by decay. |
| `score`, `last_seen` | For learned terms: the decayed message count and when the term was last typed. |

A project can also carry terms: a plain text file in the project, one term per
line, read for dictation into a session of that project (open question 5 asks
where it lives). It holds terms only, never aliases, and a personal entry for the
same term wins. Section 8 says why. Because the STT routes carry no session, Phase
5 also adds the session id to `/api/ws/stt` and `POST /api/stt/transcribe` so the
gateway can find the project.

### 5.3 How a transcript is corrected

A pure function, `correct(text, vocabulary)`, applied to the transcript text right
after the redactors: after `_redacted` at the three streaming sites, and after the
inline redactors in `api_stt_transcribe`. Its output replaces the redacted text for
every consumer at that point (the client, the endpointer and `voice_metrics`), so
they all see the same text. Partials and finals both pass through it, so text does
not change spelling when a final replaces a partial.

One shared filter of common English words, taken from a permissively licensed word
frequency list (about the 10,000 most frequent words) and named in the Phase 2
pull request, guards both collection (section 5.1) and the tiers below.

| Tier | Rule | Example | Phase |
|---|---|---|---|
| A. Same term, other spelling | A run of words equals a vocabulary term once case and the joiners ` `, `-`, `_`, `.`, `/` are ignored. It is replaced with the stored spelling. A term that is a common English word (a hand-added `Go`) is re-spelled only inside a sentence written mostly in another script. | `iceberg` to `Iceberg`, `pr` to `PR`, `iceberg rust` to `iceberg-rust`; `let's go` stays as it is | 2 |
| Alias | Text equal to a personal entry's `heard_as` is replaced with its term. In a script written without spaces the alias is matched as a run of characters. Settings warns when such an alias is shorter than 3 characters, because a short run can sit inside an unrelated word. | `靠面` to `commit` | 2 |
| B. Near miss | A Latin token of 5 or more letters that is not a common English word, has the same consonant skeleton as exactly one vocabulary term that is not a common word either, and is within an edit distance of 2 of it (and of at most a third of the term's length), case ignored. | `Aceberg`, `isberg` to `Iceberg` | 3 |

The consonant skeleton is the lower-cased token with `c` before `e`, `i` or `y`
written as `s`, vowels and `y` dropped, and repeated letters collapsed: `Aceberg`,
`isberg` and `Iceberg` are all `sbrg`.

Tier B is the one that can be wrong, and the rule above is what similar products
converged on to contain it: the common-word filter keeps `commits` from becoming
`commit`, the length floor keeps short terms away from ordinary words, and a term
that is itself a common word is assumed to be heard right. Unlike those products,
Tier B here also runs on a Latin token inside a sentence in another script, which
is the case section 2 measured; there the token is a second-language term by
construction, so the common-word filter is the only test of whether it is an
ordinary word. Phase 3 still ships behind its own switch and is gated on a measured
false-correction rate (section 6).

Tier A and Tier B touch Latin-script tokens only. Tier A changes the case and
joiners of a term, so `iceberg rust` can become the one token `iceberg-rust`.
Tier B replaces one token with one vocabulary term. Neither changes the text
around it. An alias replaces exactly the text the person entered for it.

What fixes each error measured in section 2:

| Heard | Meant | Fixed by |
|---|---|---|
| `iceberg` | `Iceberg` | Tier A, once learned |
| `Aceberg`, `isberg` | `Iceberg` | Tier B, once learned. Tier B is Phase 3, which is not yet accepted |
| `isper` | `Iceberg` | An alias added by hand |
| `靠面` | `commit` | An alias added by hand |
| `Catapult` | `catalog` | An alias added by hand |
| `SPECT` | `spec` | An alias added by hand |
| A whole sentence returned as English | | Nothing here; it is a recogniser error |

Learning is in two rows of this table, both for `Iceberg`. Learning only puts the
term in the list; a tier does the correction. The first row needs Tier A (Phase 2).
The second needs Tier B, which is Phase 3: it is blocked on open question 1 and not
yet accepted, so until it ships a learned `Iceberg` does not fix `Aceberg` or
`isberg`.
A person can get the same result without learning by adding `Iceberg` by hand in
Phase 1. `commit`, `catalog` and `spec` are common English words, so they are never
learned (section 5.1), and each of their errors is fixed by an alias, which is
always added by hand.

### 5.4 Settings

| Key | Default | Meaning |
|---|---|---|
| `stt.vocabulary_learning` | `false` | Collect terms from the person's typed messages. Off by default; that is settled (section 10, question 2). |
| `stt.vocabulary_correction` | `true` | Spell transcripts with the vocabulary. With an empty list it does nothing. |

Settings, Voice gains a Vocabulary section: the two switches, the list (term, its
alias if it has one, and how often it was seen), Remove, Add, and Clear all.

### 5.5 Relation to other work

- **`rfc-pluggable-speech-providers.md` (implemented)** defines the provider seam.
  Correction runs after it, on the text every provider returns, so a registered
  provider needs no change.
- **`rfc-computer-use-ask-app.md` (draft)** reuses `/api/ws/stt` for a hands-free
  duplex session and adds `stt/stability.py`, a tracker of stable partials fed where
  the endpointer is fed. Correction runs before the endpointer, so the tracker sees
  corrected text too. A Tier A join can change the token count between a partial
  and a later one; because partials and finals are corrected the same way, the
  count is stable for a stable transcript. Correction applies to duplex and
  comment-box captures as well: it runs on the gateway and sends nothing anywhere,
  so the consent reason that keeps AI Cleanup off duplex captures does not apply.
  Learning never reads them, because it reads only typed messages.

## 6. Migration plan

| Phase | Ships | Exit criteria |
|---|---|---|
| 1. Store and settings | The file, its read and write routes (the person only), the Settings section with Add (term and optional alias), Remove and Clear all. The `stt-vocabulary` leaf joins `_CREW_SECRET_LEAVES` in `src/kiro_crew/security/paths_lists.py`, which expands into `_SENSITIVE_HOME_DIRS` under each data-home prefix (read and write blocked at the tool gate), `_CREW_HIDDEN_LEAVES` in `src/kiro_crew/sandbox_leaves.py` (masked from every sandboxed process, whatever the harness), and `_CREW_PRECREATE_HIDDEN_DIR_LEAVES` in `src/kiro_crew/sandbox_precreate.py` (the directory is created lazily, and a mask can only bind a path that exists). It is a top-level leaf because a mask covers the leaf and not its ancestors. No collection, no correction. | A term added in Settings survives a restart; a removed term is in the blocked list as a hash; a second person in a Shared Crew cannot read the first person's list through the routes; an agent `fs_write` and a sandboxed shell write to the file are both refused, and so is an agent read. |
| 2. Tier A and alias correction | `correct` at the four sites, the common-word filter, `stt.vocabulary_correction`, and the matching update to `docs/system-specs/modules/stt-streaming.md`. | With `Iceberg` in the list, a final `iceberg` from each of the `local`, `apple`, `transcribe`, `codex` and a registered provider reaches the client as `Iceberg`; with `Go` added, `let's go` is unchanged and `用 go 写` becomes `用 Go 写`; with `靠面` as an alias of `commit`, `靠面之后` reaches it as `commit之后`; with the switch off or the list empty, every transcript is byte-identical to main. |
| 3. Tier B correction | Near-miss replacement, behind its own switch, off by default. Blocked on open question 1. | On the recorded set, `Aceberg` and `isberg` become `Iceberg`, and no token that was already right is changed; on a held-out set of at least 500 ordinary mixed-language sentences, no word is changed. |
| 4. Learning | Collection at send time, `stt.vocabulary_learning`, and the dictated flag on every send route. Does not depend on Phase 3 and can ship before it. | A typed mixed-script message adds its terms; the same message with dictated words adds none, on each of composer send, pane send, steer, and a queued or restored send; a message typed in an Incognito chat or a Temporary chat adds no term and changes no score; a credential-shaped token is never stored, and a test proves it with credential redaction off (the default, published as off) for a message collected inside the `chat` seam, and again with it on; a common English word is never stored; a removed term does not return. |
| 5. Project terms | The project file, merged under the personal list, and the session id on both STT routes. Blocked on open question 5. | A term in the project's file is used in a session of that project and in no other; a line that is not a plain term is ignored; a personal entry for the same term wins. |

Each phase is one pull request and can be abandoned without undoing the ones
before it.

Phases 1 and 2 do not need Phase 4. The case for Phase 4 is weaker than the first
version of this RFC said: on the measured set it would learn one term, `Iceberg`,
which a person can add by hand in Phase 1. Phase 4 is worth building only if use of
Phases 1 and 2 shows that people dictate terms that are not common English words
and do not add them to the list. This RFC has no such data.

## 7. Backward compatibility

Both keys are new. With learning off and an empty list, nothing changes for anyone.
The file is new and has a version field; no existing file or config key changes
meaning.

## 8. Security and privacy considerations

- **The list is derived from the person's own messages.** It holds terms, not
  sentences, but a term can be a project or customer name. It stays in the data
  home, is never sent to a model or a speech provider, and is never logged.
- **The list spans sessions, so agents cannot read it.** It gathers terms from
  every session a person typed in. An agent in one session that could read it would
  learn terms from the person's other sessions, and on a Shared Crew host from other
  people's files. The file is therefore withheld from agent tools and from the
  sandbox (Phase 1). Writing it would let an agent change what a person's dictation
  says, which the same rule refuses. AGENTS.md says never to add a sandbox mask
  that a task did not ask for, so accepting this RFC means accepting this one new
  mask, on the `stt-vocabulary` directory only, because without it an agent in any
  session could read or rewrite a list built from all of a person's sessions.
- **People in a Shared Crew.** The routes serve only the person the file belongs
  to. The owner runs the host and can read any file in the data home, as for every
  other per-person file; the routes add no access beyond that.
- **Learning is off until the person turns it on.** The default is settled
  (section 10, question 2).
- **Nothing is learned from an Incognito or Temporary chat** (section 5.1).
- **The collector always runs the full credential scan.** Credential redaction is
  off by default and is skipped inside the chat output paths, so the collector does
  not rely on it: it scans inside `always_scan()` whatever the setting is (section
  5.1), and Phase 4 tests that with redaction off.
- **Correction changes the text a person sends.** It runs before the text is shown,
  the person sees the corrected text in the message box before sending, Tier A only
  re-spells a term the person typed or added that way, and a common English word is
  left alone outside a sentence in another script.
- **A project's file is untrusted input.** A cloned repository must not be able to
  change what a person's dictation says. That is why a project contributes terms
  only: with Tier A a term can change the case and joiners of words the person
  said, never which words. An alias maps one text to another, so a project alias
  could turn "staging" into "production"; aliases are personal and typed in by the
  person.

## 9. Alternatives considered

| Alternative | Why not |
|---|---|
| A hand-written list only | It works, and it is Phases 1 and 2. Learning adds to it only the terms that are not common English words; in the measured set that is one term. That people will not maintain a list is an assumption here, not a measurement, so this may be where the work stops (section 6). |
| A provider-side vocabulary for every provider | Each provider has its own mechanism or none. `transcribe` has one; the local model has a decoder prompt; a registered provider may have nothing. |
| A decoder prompt for the local model | Measured at `bf58b1ff7d` on a branch: it fixes spelling for the local provider, but the model that benefits most is slower than real time on a CPU-only host, and it does nothing for the other providers. It can read this vocabulary later. |
| Let AI Cleanup change words | It sends the transcript to a model, and its rule that no word may change is what makes it safe to leave on. |
| Tell the agent the vocabulary instead | The agent would understand `Aceberg`, but the person still sees and sends the wrong text, and search, titles and memory keep it. |

## 10. Open questions

1. **Tier B's false-correction rate.** The common-word filter is the guard similar
   products rely on, but its rate on mixed-language text is unmeasured here. Phase 3
   needs a labelled set of at least 500 sentences, not four recordings, before it
   ships. Who supplies it, and is 500 enough?
2. **Default for `stt.vocabulary_learning`.** Settled in review: off, because it
   reads chat messages. What stays open is whether learning (Phase 4) is built at
   all; section 6 says what evidence that needs.
3. **Default for `stt.vocabulary_correction`.** On is proposed, because it acts
   only on terms the person added or allowed to be learned.
4. **Should agents ever read the list?** Withheld is proposed in section 8. A
   future decoder-prompt or agent feature may want read access to the person's own
   list from that person's sessions only; that needs a per-caller read path the
   sandbox does not have today.
5. **Where does a project's term file live?** A file under the project's `.kiro/`
   directory fits how a project already carries steering, and can be committed so a
   team shares its terms. Phase 5 waits on a maintainer naming the path.
