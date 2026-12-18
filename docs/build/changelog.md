# Writing a CHANGELOG.md section

`CHANGELOG.md` is written **only when a version is bumped**, and everything already
in it is immutable. This doc is the spec for the section itself: when it is written,
what shape it takes, and what the format budget refuses. Cutting the release the
section belongs to is [release.md](release.md).

Two halves enforce the rules. The `changelog-is-written-at-version-bump-only` rule in
`AUTOSDE.yaml` applies the judgment a reviewer has to make (is this a commit dump?
should this PR be touching the file at all?), and
`scripts/check_changelog_history.py` enforces what needs no reading: every section the
base documents as shipped survives byte-identical, and the file contains **only**
shipped sections. The parser that renders it into the dashboard is
`src/kiro_crew/changelog.py`.

## When it is written

- **Your feature PR does not touch `CHANGELOG.md`.** The release PR writes the
  section covering everything that shipped. A per-PR changelog line is how the file
  grows into something nobody reads, and how it acquires an `## [Unreleased]` section
  that then has to be untangled at release time. The commit subject is the record
  until a bump names it.
- **There is no `## [Unreleased]` section, and the gate refuses one.** To see what is
  pending, read `git log --oneline <last-tag>..HEAD`. With shipped sections frozen, a
  changelog diff adds exactly one new section, because there is nowhere to append a
  per-PR line to. A release on the newest line prepends it. A patch release on an
  older line is mirrored to `main` in version order: its section sits below the newer
  line's section, byte-identical to the one on its release branch.
- **Never delete or edit a shipped section.** A release PR adds one section and
  leaves every earlier one byte-identical. This has already gone wrong once: a section
  was *replaced* rather than prepended and 322 lines of released history went with it,
  which no test caught and a user reported as an empty Releases page. The one rewrite
  the gate accepts is the port of a release's own text to `main`, when `CHANGELOG.md` is
  the only changed path and the section is byte-identical to the one on the release
  tag, or on the release branch while that tag does not exist yet
  ([release.md](release.md) § Changelog).

## The heading shape

**One section per release, newest first**, headed exactly `## [X.Y.Z] - YYYY-MM-DD`
with a plain hyphen. The parser also accepts the em and en dashes older sections
carry, but new sections do not use them. The date is the day the section is written,
at the release-candidate cut, and is not rewritten when the stable tag is cut.

Never a prerelease spelling: `0.3.0-insider.9` and `0.3.0-rc.2` are drafts of `0.3.0`,
are folded onto it by the parser, and must not get their own heading. The gate refuses
those too, so a release branch writes its section once under the release's final
heading rather than carrying a draft it renames later. A stable release must also
never ship a version number carrying a prerelease suffix at all; that constraint and
its one escape hatch are in [release.md](release.md).

## Format

The `[0.6.0]` section is the reference.

- A one-to-three sentence opening paragraph naming the release's theme. Not a count of
  commits.
- Then `###` subsections grouped by **what the reader gets**, ordered most interesting
  first. Never group by commit type: nobody opens a changelog looking for the
  refactors.
- **Three sentences per subsection, at most.** A subsection is up to three bullets of
  one sentence each, or one short paragraph. The budget is what forces the edit: the
  three things a reader of that area most needs to know survive, the rest is folded
  into one of them or dropped. Past three, split the theme or cut.
- Each bullet is `- **Short name**: what the user can now do`, one sentence, in plain
  language and the present tense.
- **No em dashes or en dashes anywhere in the section**, in headings, bullets or prose.
  Use a colon after the bolded name, a comma or a full stop elsewhere.
- Describe the capability, not the mechanism. No commit hashes, PR numbers, file paths,
  module names, or internal vocabulary.
- **Never generate the section from a commit dump.** A list of commit subjects, a
  `Bug Fixes (88 total)` header, or a trailing `and 65 more (see commit log)` is the
  failure mode this format exists to prevent. Fixes that are invisible to the reader
  are simply left out; fixes that are visible are described as an outcome and folded
  into the subsection they belong to.
- **The budget, not the range, decides the length.** A release covering twice the
  commits still gets three sentences per subsection; it earns more subsections only
  when it shipped more distinct things a reader gets. The showcase body carries new
  surfaces, new capabilities, and perceptible performance changes; everything
  fix-shaped goes to the grouped tail.

## Say where every feature lives, and how it is turned on

Name the page, panel and control, the composer button, the CLI command or the config
key in the same sentence ("under Developer → Agent Backend", "the composer's + menu
gains a Sketch row", "`kirocrew config defaults --adopt`"), and name the gate when
there is one (Developer Mode, Feature Previews, a default-off setting, a required
binary).

Verify each location in the code, not from the commit message: a panel that sits
behind Developer Mode, a component that is never mounted, or a label that differs from
the commit subject are all things a first-pass draft gets wrong. A reader who cannot
find the switch did not get the feature. This applies to default-on features too — a
shipped-by-default surface is just as undiscoverable when the section never names
where it is.

A subsection whose whole surface sits behind Developer Mode or Feature Previews
carries `(Preview)` at the end of its heading, so the reader knows before the first
bullet that it is opt-in.

## The named sections

- **No `### Before you upgrade` section.** The changelog says what a reader gets, so
  a release does not open with an enumeration of removals, moved defaults and
  tightened gates, and does not carry one further down either. A withdrawal or a
  migration step needs more room than a changelog line and a reader who will act on
  it, so it belongs in the release announcement and in the docs for the area that
  changed, not compressed into a bullet next to a new feature. Older sections carry
  one; leave them alone and do not add one to a new section.
- **A closing `### Notable fixes` section is allowed, and is not a commit dump.** It
  exists so a reader can check whether their particular annoyance is gone, written as
  what is now true ("Teams retries a rate-limited message instead of dropping it").
  Group the fixes by area into prose paragraphs under a bolded lead
  (`**Chat and sessions.** ...`), and hold each paragraph to the same three-sentence
  budget as a subsection. What makes it a dump instead is a total count, a bare commit
  subject, a scope prefix, or an "and N more" tail; it carries none of those, and a fix
  nobody would notice does not earn a line.
- **No `### Contributors` section.** The GitHub Release page renders its own
  contributor block from the tag range, natively, so a list in the changelog
  duplicates it. Older sections carry one; do not add one to a new section, and do not
  hand-write one into the release notes either.

## Verify coverage against the commit range

Partition `git log <last-tag>..HEAD` and account for every commit, because the
omissions are systematic rather than random: a change whose subject names one subsystem
while touching a shared surface is exactly what a keyword or path scan misses, and
nothing downstream ever reports it.

It is also systematically biased *against* the release's headline: the PR that lands a
large surface is the least likely to have spent effort on a changelog line, so an
accumulated file over-represents small fixes and omits the features people upgraded
for.

Accounting for a commit does not mean writing it up. The budget above decides what
survives, and the rest is a deliberate, recorded cut.

## Review the prose before anyone else reads it

A section can meet every rule above and still go unread: wordy, the headline buried, or
phrased like generated text. The GitHub Release body is rendered from it, so before the
release PR asks for review the section passes at least three rounds of adversarial
review.

- **The reviewer is a different model family from the author.** Pin GPT 6.2 Astra
  (`gpt-6.2-astra`). When the account does not serve it, use the newest served `gpt-6.`
  model and say so in the verdict. When no GPT model is served, the section is
  unreviewed: say that in the release PR body rather than reviewing on the author's own
  model.
- **Each round is a fresh, read-only reviewer** that sees only the section and the rules
  in this doc. It reads as a busy user would, once, and marks each finding BLOCK (a
  reader would skip, misread or distrust it) or NIT. It attacks: a sentence that needs a
  second read; words that can go; promotional or generated-sounding phrasing (delve,
  crucial, robust, seamless, unlock, "Additionally" openers, a closing summary); the
  change most readers upgraded for not coming first; a bullet that does not make sense
  with its heading hidden; a claim of speed or safety with nothing behind it; an item no
  reader would try, click or notice. Every finding quotes the text and proposes a
  rewrite.
- **The author fixes or rebuts every BLOCK** and keeps every fact, location, command,
  config key and version unchanged. A rewrite that changes one of those is rejected; a
  finding that says a fact is wrong is checked in the code, not adopted.
- **Stop after round 3 only when round 3 has no BLOCK.** Otherwise keep going, up to five
  rounds, then leave the open findings for the release owner to decide.
- **The release PR body records the result** in one line: the rounds run, the model, and
  each round's verdict.

Two rules from public changelog guides belong in every draft before round 1: each bullet
reads alone with its heading hidden, and each item passes a newsworthiness test: would a
reader care enough to try it? An item that fails is cut, not reworded.
