---
title: Lesson headlines -- when the standing rules outgrow the session-start budget, every left-out rule arrives as one line, its full text on demand
summary: "Nothing built; it changes no code. Verified at `a9d10cd1f1`: the standing rules share a 37,000-character session-start budget (`_LESSONS_STARTUP_CAP` in `context_assembly/budget.py`), `render_lesson_tier` (`lesson_validation.py`) skips a rule that does not fit and adds an omission line with a count, and with `memory.lesson_topic_index` at `enforce` a left-out rule is only counted inside a topic line, so on a synthetic store of 200 rules 114 reach the session with no text. Proposes `memory.lesson_headlines` (`off` by default, `shadow`, `enforce`): under `enforce` each left-out rule gets one line after the omission line, its first sentence cut to 120 characters and its lesson key, so `memory_recall mode=open` returns the whole rule, in its own room of at most 16,000 characters that never takes room from the rule block or the findings block. A default install sends the same bytes. Three slices, ten open questions. Tracks [#20445](https://github.com/kirodotdev/KiroCrew/issues/20445)."
status: draft
author: javenciu
created: 2026-12-08
last-audited: 2026-12-09
audited-at: 688dc711a8
doc-pr: null
implementation-prs: []
tracking-issues: [20445]
supersedes: []
superseded-by: []
---

# RFC: Lesson headlines for the rules the session-start budget leaves out

- Status: draft. Nothing here is built. Evidence: section 12 (a synthetic store, a prototype outside
  the tree, every number below).
- Builds on: the topic index (#44695, `memory.lesson_topic_index`), the rule tier's cut
  (`lesson_validation.py` `render_lesson_tier`), the authority order and the fold, and
  `memory_recall` `mode: open`.
- Related: #46786 (lesson triggers at the tool call, draft RFC), `rfc-pinned-memory.md`,
  `rfc-memory-injection.md` (the P5 budget model and the P6 rollout contract this stage follows).

## 1. Summary

A store's standing rules share a 37,000-character session-start budget. When they do not fit, the
rules left out reach the session only as a count on the omission line, or, with
`memory.lesson_topic_index` at `enforce`, as a count inside a topic line. A rule the model never sees
cannot be followed, and it returns only if the model happens to ask `memory_recall` for it.

This RFC proposes one setting, `memory.lesson_headlines` (`off` by default, `shadow`, `enforce`). Under
`enforce`, each rule the budget left out gets one line after the omission line: the first sentence of
its rule part, cut at a word boundary to 120 characters, and the lesson's key, so
`memory_recall mode=open` returns the whole rule. Rules that fit keep their full text exactly as today.
The lines get their own room, capped at 16,000 characters, and never take room from the rule block or
from the findings block. Rules that do not get a line still fall to the topic index when it is on.
`shadow` sends nothing and records on the injection receipt what `enforce` would add. No model call
and no embedding happens at session start.

On a synthetic store of 200 standing rules and 1,500 findings, today's block sends 86 rules whole and
leaves 114 out with no text (77 and 123 with a first message). With this setting at `enforce`, all 114
(all 123) arrive as a line, for 13,880 (14,817) more characters.

## 2. Motivation

### 2.1 What main does today

Read at `688dc711a8`; names, not line numbers.

- `context_assembly/store_admission.py` `_lessons_renderer` asks the store for the two lesson tiers
  with window-independent budgets: the rule tier gets `_LESSONS_STARTUP_CAP` (37,000 characters,
  `context_assembly/budget.py`), the findings tier `_LESSON_EXPERIENCE_CAP` (5% of 33,000, 1,650).
- `vector_memory_runtime/lessons.py` `get_lessons_context` ranks the rows against the first message,
  orders the rule tier by authority (`memory_rule_authority.py` `by_authority`, default `enforce`:
  rules a person taught first), folds copies (`memory_lesson_fold.py`, default `enforce`), and hands
  the ordered list to `render_lesson_tier`.
- `render_lesson_tier` keeps rows in order, skips a row that does not fit and keeps going, then adds the
  omission line: "omitted N of M retained rules above the 37000-character rule budget ... read them
  with learn_list or use memory_recall." The kept rows come back through `kept_out`.
- When rules were left out and `memory.lesson_topic_index` is not `off`, `_with_topic_index` groups the
  left-out rules (`memory_lesson_topic_index.py` `group`) and renders at most 1,500 characters of
  topic lines (`render`): three label words and a rule count each.
- A left-out rule can come back three ways, none of them certain: `memory_recall` (auto: one third of a
  3,000-character reply for lessons, ranked with findings), `learn_list` (50 rows a page by default,
  at most 500, newest first, taking only `limit` and `offset`), and the per-turn read
  `memory.inject_lessons_per_turn` (off by default; up to 3 lessons sharing two rare stems with a
  follow-up message).
- `memory_recall mode=open` with `key:lesson.<12 hex>` (`memory_recall_open.py` `find_record`) already
  returns one lesson's stored rule and clause, under the same scope gate as recall.

### 2.2 Measured on the synthetic store

200 standing rules (140 taught by a person, 60 extracted; rendered length median 355, p90 826, total
82,368 characters; 163 with a NOT clause), 1,500 findings, with and without stored vectors. Shipped
budgets and defaults. (How they were measured: section 12.)

| | No first message | With a first message |
|---|---|---|
| Rules sent whole | 86 | 77 |
| Rules with no text | 114 | 123 |
| Left-out rules taught by a person / extracted | 54 / 60 | 63 / 60 |
| Topic index at `enforce` (vector store) | +860 characters, 21 topics naming all 114 | +823, all 123 |
| Topic index at `enforce` (no vectors) | +140 characters, one topic of 114 | +136, one topic of 123 |

Every extracted rule is among the left-out ones, because the authority order puts taught rules first.
The topic index names what the left-out rules are about. It sends no rule text, and without stored
vectors it collapses to one line per stored category.

### 2.3 The request

Issue #20445 asks for exactly this case: when the cap is exceeded, a compact index of the omitted rules,
one line each, with the body on demand. It is parked; its triage note asks for a design through this
process. The topic index (#44695) was the first step. The maintainer ruling on #46016 keeps vector
stores uncapped, relying on the block that "stays inside its budget and says how many lessons it leaves
out and where to read them", so stores larger than the budget are expected to stay.

## 3. Goals

1. Every standing rule that today gets no text gets one line, while the line room lasts.
2. A rule's whole text is one call away, by an id the line carries.
3. Nothing a session is sent today is shortened, dropped or reordered.
4. Default installs send the same bytes. Rollout is `off`, then `shadow`, then `enforce`.
5. No model call, no embedding, no new dependency at session start.

## 4. Non-goals

- Changing which rules the rule block keeps, their order, or the 37,000 budget.
- Shortening a kept rule, or dropping NOT clauses to fit more (section 9, alternative d).
- A store cap (ruled out on #46016), or making the budgets config keys (#20445 item 2).
- A new tool: `memory_recall mode=open` exists.
- The findings tier, explicit `memory_recall` rendering, and the JSONL store (`learn.py` `LessonStore`,
  whose rows carry no key `open` can read).
- Turning the setting on by default. That is a later product decision with its own evidence.

## 5. Design

### 5.1 Where it runs

In `get_lessons_context`, at the step where main already calls `_with_topic_index`: after
`render_lesson_tier` returned the rule block, the omitted count and the kept rows. The step becomes one
overflow step with two optional parts, in this order:

1. headlines (this RFC), for left-out rules in rule-block order while the line room lasts;
2. the topic index (#44695, unchanged), over the left-out rules that got no line.

With both at `enforce` and room for every line, the topic index has nothing left to index and renders
nothing. With only the topic index on, today's behaviour is unchanged. One list of left-out rules, one
receipt helper (`injection_receipts.record_stage`), one hashed member tag
(`memory_lesson_topic_index.member_tag`), one shadow-report scorer.

### 5.2 The line

```
[Rules left out above for space, one line each. A line is a pointer, not the rule: before acting on one, read it whole with memory_recall mode=open and the id shown.]
- Restart the fodenden lomolo once per rituri and record the vorrihu in the vehubri. [key:lesson.0533b7e6c518]
- Cache the bribrimo momosa with the prifosa husaden only after the quadenden is shared, but leave the nelzovor sadensa… [key:lesson.6a3e1e72b795]
```

(Two synthetic rules from the probe store. The second is cut: its first sentence goes on "alone
unless the kaquatu momosa asks for it, and push the quazogal quadenden only when the zoveden prifomo
is shared", two conditions the line does not carry.)

- **Headline.** The rule part's first sentence (up to the first `.`, `;`, `:`, `!` or `?` followed by
  a space or the end, and the CJK marks `。！？`), whole when it is 120 characters or fewer, else cut at
  the last space before 120 with `…`. Text without spaces is cut at 120. Plain string methods, no
  regex. The NOT clause is never in a headline.
- **Id.** `[key:<lesson key>]`, the exact form `memory_recall mode=open` takes. 26 characters a line.
- **Header.** Says a line is a pointer and names the call. It does not tell the model to follow the
  line: a cut sentence can drop the condition that limits a rule (section 5.6).
- The omission line is unchanged and still comes first.

### 5.3 The room

- Its own room: at most `HEADLINE_CHARS_CAP` = 16,000 characters, header included.
- Bounded by the ceiling the lesson blocks share: never more than the ceiling minus the rule block
  minus the findings budget, so under a tight ceiling the lines shrink first and the findings block
  keeps its room. (The topic index today takes its room before the findings tier is sized, which the
  design review on #44695 noted; this stage does not repeat that.)
- Not a share of the 37,000 rule budget. A share would send fewer rules whole: 12, 20 and 31 of today's
  86 lose their full text at 10%, 20% and 30%.
- A line that does not fit is skipped and the next one is tried, as `render_lesson_tier` does.

On the synthetic store 16,000 is enough for every left-out rule at 120 characters (13,880 and 14,817).
A store with more left-out rules gets lines for the first ones in rule-block order (person-taught first)
and the topic index, if on, for the rest.

### 5.4 Modes

| Mode | Prompt | Receipt |
|---|---|---|
| `off` (default) | today's bytes; nothing computed | nothing |
| `shadow` | today's bytes | `lesson_headlines` stage: policy version, `chars` that `enforce` would add, 6-hex member tags of the rules it would line (never text) |
| `enforce` | lines after the omission line | the same stage record |

Unknown stored values read as `off`, as for the other memory stages. Incognito and temporary sessions
write no receipt; minimal-context starts render no rule block, so no lines.

### 5.5 Shadow report

`kirocrew memory shadow report` gets a `lesson_headlines` row scored like the topic index row: *seen* =
session starts whose rule block left rules out; *changed* = rules a line would name; *miss* = a lined
rule that the same session later received through `memory_recall` (auto or `open`) or re-taught with
`learn_add`; *ctrl* = the same for a hashed sample of kept rules; verdict `wait` until 14 days and 200
session starts. Under `shadow` the model sees no lines, so the misses are the baseline `enforce` must
change. Under `enforce` the same counts show how often a lined rule is opened; whether it was opened
before the work it governs needs the task-outcome check of open question 10. Whether `open` calls
already reach the outcome trace the topic-index row reads is to be checked in slice 2
(`dashboard/handlers/memory_member.py` `_stamp_mode_recall` stamps the modes other than auto).

### 5.6 What a reader loses

On 40 sampled left-out rules, a 120-character headline cut off a condition word (only, unless, before,
after, when, if, until, except) inside the first sentence for 10 and left one in the next sentence for
4; 35 of 40 had a NOT clause that no headline carries. At 160 characters the counts were 4 and 5; with
the whole first sentence, 0 and 6. The rate is the generator's, but the direction holds for any cut:
a headline is a pointer. The header says so, and the id makes the whole rule one exact call away
(40 of 40 sampled keys returned the whole rule and clause through the `open` lookup).

### 5.7 How it fits what main has

- **Topic index.** Composes over the rules that got no line (5.1). On the synthetic store with an
  8,000 cap, 66 rules got lines and the index named the other 48 in 344 characters.
- **Fold.** Folded rows leave the list before the cut, so they never get a line; the "Folded N" line is
  unchanged.
- **Authority order.** The lines follow the rule-block order, so person-taught rules get lines first.
- **Pinned memory.** Pinned keys are excluded before ranking (`exclude_keys`) and sent whole, so they
  are never left out and never get a line.
- **Per-turn read.** Its shown check compares a lesson's full text with the startup block, and a line
  is not the full text, so a lined rule can still arrive whole when a follow-up matches it, once per
  session. The two overlap by one line per such rule.
- **Compaction and refit.** The block is rebuilt after compaction, lines included. When protected
  content passes the ceiling the renderer runs again with less room and the lines shrink first. A stale
  shadow record on that refit is the same known corner #44695 rebutted.
- **Sub-agents and the recall child.** A child whose parent includes the lessons group runs the same
  renderer; one whose lessons are withheld renders no rule block. The mode reaches the recall child
  through its job arguments, as `lesson_topic_index` does (`recall_pool.py`).
- **Lesson triggers (#46786).** Independent. A trigger fires at the tool call whether or not its lesson
  reached the prompt; a line makes the rule visible at session start. They share no code. If both land,
  a rule with a `block` trigger stays enforced even when only its headline was sent.
- **Memory providers.** The recall route refuses every mode but `auto` while a provider replaces or
  augments the store (`memory_member.py`, 409), so there the id cannot be opened. Open question 9.

### 5.8 What it costs

| Store and setting | Characters added at each session start and after each compaction |
|---|---|
| any store, `off` or `shadow` | 0 |
| a store whose rules fit the budget, `enforce` | 0 (no rule left out) |
| synthetic 200 rules, `enforce`, no first message | 13,880 (lessons context 38,552 to 52,432) |
| synthetic 200 rules, `enforce`, with a first message | 14,817 (38,624 to 53,441) |
| any store, `enforce` | at most 16,000 |

Build time: the lines took 0.16 to 0.32 ms on the synthetic store, against 13 to 27 ms for the whole
block build (warm medians, one machine). A shadow record holds one 6-hex tag per lined rule: for 114 rules about 1 KB of JSON (arithmetic, not
measured).

### 5.9 Rollback

`kirocrew config set memory.lesson_headlines off`. The stage writes no store row, so nothing needs
undoing.

## 6. Migration plan

Each phase is one pull request, independently shippable and abandonable. Sizes are estimates against
the pull request that added the topic index (#44695: 499 added source lines in 11 source files, plus
config, docs, specs and tests); "source" means `src/kiro_crew/**/*.py`. Base: origin/main `a9d10cd1f1`.
This RFC goes first as a docs-only pull request.

1. **Slice 1: setting, shadow and enforce** (about 180 source lines, 8 files). Exit: with the setting
   `off` and with `shadow`, a store with left-out rules renders byte-identical blocks with the same
   kept ids; `shadow` records only hashed tags; `enforce` adds exactly the recorded `chars` after the
   omission line and before the topic index; kept rules and the findings block are byte-identical in
   every mode; the room bound holds at a tight ceiling.
   - Files: `memory_lesson_headlines.py` (new, 80: `configured_mode`, `headline(text, n)`,
     `render(left_out, room)`, `HEADLINE_CHARS_CAP` 16,000, `HEADLINE_CHARS` 120, `HEADER`,
     `POLICY_VERSION`); `vector_memory_runtime/lessons.py` (40: the `_with_topic_index` call becomes
     one overflow step, headlines first, then the topic index over the rows with no line, and a new
     keyword `lesson_headlines="off"`); `injection_receipts.py` (20: the stage and its fields);
     `config/memory_sections.py` (25); `config/section_builders.py` (2); `store_admission.py`
     `_lessons_renderer` (5); `vector_memory.py` (3); `recall_pool.py` (3). Also the config baseline,
     user docs, system specs and `test/test_memory_lesson_headlines.py` (new).
   - Fails first, on a real store file with more rules than the budget (the pattern of
     `test/test_memory_lesson_topic_index.py`): `off` and `shadow` render the same bytes, and a
     mutation that lets `shadow` add a line fails; `enforce` adds exactly the recorded `chars`, and a
     mutation that shortens a kept rule or takes room from the rule budget fails; a ceiling with room
     for the findings budget and two lines renders two lines and the full findings block; a lined
     rule is in no topic; the headline cut rules of 5.2 hold; every line's id opens through
     `memory_recall_open.find_record` to the same row.
   - Sends: `off`, today's bytes and nothing computed. `shadow`, today's bytes and one receipt stage
     per session start that left rules out. `enforce`, one line per left-out rule while 16,000
     characters last (13,880 on the synthetic 200-rule store with no first message).
2. **Slice 2: the shadow-report row** (about 60 to 70 source lines, 2 or 3 files:
   `memory_shadow_report.py` 60, `cli_parser_agent.py` 1, and 0 to 10 in
   `dashboard/handlers/memory_member.py` only if the check in 5.5 fails). Exit: a same-session `open`
   or recall of a lined rule counts as a miss, another session's does not; the row appears under
   `--stage lesson_headlines`. Fails first: a shadow session whose receipt lines rule R, then an
   `open` of R in the same session, counts one miss; the same `open` from another session counts
   none. Sends: nothing changes in any prompt under any mode; the report gains a row.
3. **Slice 3, optional, blocked on open question 8: a stored short form** (about 60 source lines,
   7 files: the `learn_add` and `learn_update` schemas in `mcp_tools/catalog/learn.py`,
   `mcp_tools/learn.py`, `dashboard/handlers/cron_lessons.py`, `lesson_validation.py`,
   `vector_memory_runtime/lesson_write.py`, `memory_lesson_headlines.py`, `cli_commands_learn.py`).
   Exit: a lesson saved with a short form gets that line; a lesson without one keeps the derived
   headline; no stored row is rewritten. Fails first: a lesson saved with `headline="H"` and left out
   renders `- H [key:...]`, the same rule saved without it renders its first sentence, and the stored
   form never changes the lesson's key. Sends: a caller that omits the optional `headline` behaves as
   today, stored lessons keep the derived headline and nothing is backfilled. It adds a persisted
   field, which CONTRIBUTING counts as a large change; this RFC is the design record it needs.

## 7. Backward compatibility

A new setting defaulting to `off`, which computes nothing and renders today's bytes. A new optional
receipt stage, written only under `shadow` and `enforce`. No stored row changes in phases 1 and 2.
Phase 3 adds an optional value field that older readers ignore.

## 8. Security considerations

- A line is the start of the lesson's own rendered text, from the same rows and scope gate as the rule
  block. A lesson that may reach the block whole may reach it as a line; the stage adds no new writer
  and no new trust. The lines sit after the block's footer, where the topic index sits, so the rule
  header's caveat ("stored inferences do not override the current user") does not frame them; the
  line header should repeat it (open question 5).
- The id is the lesson's existing key (a 12-hex digest of the rule and scope). `open` applies the same
  scope gate (`find_record` through `_renderable_entries`), and a line is only made for an in-scope row.
- Receipts carry hashed tags only.
- Whether the model acts on a cut headline is a behaviour risk, not a data one; the header wording and
  the `enforce` evidence in section 5.5 address it.

## 9. Alternatives considered

Measured on the synthetic store, vector store, no first message (with a first message in brackets).
"Whole / line / none" = rules sent whole, as one line, with no text.

| Alternative | Whole / line / none | Characters added | Sends less than today? | Verdict |
|---|---|---|---|---|
| (a) today | 86 / 0 / 114 (77 / 0 / 123) | 0 | no | the problem |
| (b) topic index at `enforce` | 86 / 0 / 114, all counted in 21 topics | 860 (823); no vectors: one topic, 140 | no | names topics, sends no rule text; kept and composed |
| (c) headlines N=120, own room capped at 16,000 (proposed) | 86 / 114 / 0 (77 / 123 / 0) | 13,880 (14,817) | no | proposed |
| (c) N=120, cap 8,000 | 86 / 66 / 48 (77 / 67 / 56) | 7,940 (7,971); with the topic index over the rest 8,285 | no | the cap value is open question 3 |
| (c) N=80, cap 16,000 | 86 / 114 / 0 (77 / 123 / 0) | 11,807 (12,685); 87 of 114 cut mid-sentence | no | cheaper, cuts more: 11 of 40 sampled lose a condition inside the cut sentence |
| (c) N=160, cap 16,000 | 86 / 114 / 0 (77 / 119 / 4) | 15,459 (15,992) | no | fewer cuts (4 of 40), does not fit all with a message |
| (c) whole first sentence | 86 / 114 / 0 | 16,977 | no | no cut; 6 of 40 still narrowed by the next sentence |
| (c) without the id | 86 / 114 / 0 | 10,916 at N=120 | no | words found the rule for 38 of 40 (upper bound); the id for 40 of 40 |
| (c) a share of the rule budget, 10 / 20 / 30% | 74 / 30 / 96; 66 / 63 / 71; 55 / 94 / 51 | within 30 of today | yes: 12 / 20 / 31 rules lose their full text | rejected: shortens what is sent today |
| (d) drop NOT clauses when over budget | 0 whole, 142 rule part only, 58 none (144, 56) | none (the rule tier stays under 37,000) | yes: 72 of 86 (70 of 77) lose their NOT clause | rejected: shortens kept rules |
| (e) per-turn read on (`inject_lessons_per_turn`) | unchanged at start | 597 (734) median on a matching turn | no | reached 18 of 20 (19 of 20) left-out rules with two of their rare words, 0 of 20 with topic nouns; complementary, not a replacement |
| Whole rule part per left-out rule | 86 / 114 as rule part / 0 | 32,565 | no | twice the cost; still no NOT clause |
| Raise the rule budget to 90,000 | 200 / 0 / 0 | 48,690 (lessons context 87,242) | no | a default change for every large store, 3.5 times the cost of (c) |
| Cap the store | n/a | n/a | deletes rules | ruled out on #46016 |

## 10. What is not proposed

- No change to any kept rule, the cut, the order, the omission line or either budget.
- No default change: `off` stays the default until a separate decision.
- No model-written summary, no embedding at session start, no new regex in product code, no new
  dependency, no new tool.
- No change to the findings tier, explicit recall, `learn_list` or the JSONL store.

## 11. Open questions

Measurements are on the synthetic store of section 12. Issue #20445 is parked and its triage note asks
for a design through this process. #46016 keeps vector stores uncapped, so capping the store is not an
alternative.

1. **A setting of its own, or a mode of `memory.lesson_topic_index`?** Options: (a)
   `memory.lesson_headlines` with `off|shadow|enforce` (proposed); (b) new values on the existing key,
   such as `headlines-shadow` and `headlines`. The two stages differ in cost by about 16 times (860
   against 13,880 characters), and a store may want the index at `enforce` while headlines are in
   `shadow`, which one key with one state cannot express. (b) saves the plumbing of a new key, about
   40 lines in 5 source files. Either way the rendering goes through one overflow step.
2. **Headline length.** 80, 120 (proposed) or 160 characters, or the whole first sentence. On 40
   sampled rules a condition was lost inside the cut sentence for 11, 10, 4 and 0, and in the next
   sentence for 3, 4, 5 and 6. For 114 lines the cost is 11,807, 13,880, 15,459 and 16,977 characters.
   Also open: whether `:` and `;` should end a "sentence" (the prototype used them, so a rule written
   as "Label: text" would get a stub line).
3. **The room cap.** 8,000, 16,000 (proposed), or no cap below the ceiling. 8,000 lined 66 of 114
   left-out rules; 16,000 lined all of them in all four runs at 120 characters. At about 122 characters
   a line, a store with more than about 130 left-out rules passes 16,000 and the rest fall back to the
   topic index (arithmetic from the measured lines, not a run).
4. **Carry the id?** With `[key:...]` the whole rule is one exact `open` call away (40 of 40 sampled).
   Without it the lines cost 2,964 characters less, and `memory_recall` with the headline's words found
   the rule for 38 of 40, an upper bound because synthetic words are unique.
5. **The header's wording.** Proposed: a line is a pointer, not the rule, and should be opened before
   acting on it. The alternative is to say lined rules bind like the others. A cut headline lost a
   condition for up to 14 of 40 sampled rules, which argues against "bind"; no model was run to see
   what it does with either wording. The lines sit after the rule block's footer, so the header should
   also repeat the rule header's caveat that stored inferences do not override the current user.
6. **Mark a NOT clause?** 35 of 40 sampled rules had one and no headline carries it. A marker such as
   ` (+NOT)` would cost 7 characters a line (about 800 for 114) and tell the model the rule has an
   exception to read. Not measured with a model.
7. **Findings reserve.** The proposal bounds the lines by the ceiling minus the rule block minus the
   findings budget. Should the topic index get the same bound in the same pull request, closing the
   note on #44695, or stay as shipped?
8. **A stored short form (slice 3).** Add an optional `headline` written at save time, or keep the
   derived first sentence only. It adds a persisted field (a large change by CONTRIBUTING) and a field
   the model would write; stored lessons without one keep the derived line. The measurements say
   nothing about whether written short forms lose less than derived ones.
9. **Memory providers.** While a provider replaces or augments the store, the recall route refuses
   `open`. Options: send lines without ids there, send no lines there, or send them as elsewhere and
   let the refusal say so. Not measured.
10. **What moves a store from `shadow` to `enforce`, and what would ever change the default?** Options:
    the shadow report row alone (misses at least as often as the control, over 14 days and 200 session
    starts), or that plus the `correction_repeat` task-outcome check `rfc-memory-injection.md`
    section 5.2 describes. The default stays `off` in this RFC either way.

## 12. How the numbers were measured

Every number comes from a synthetic store and a prototype run outside the repository tree, against
origin/main `a9d10cd1f1` (2026-12-07), on a Linux x86_64 machine with Python 3.12. Times are wall-clock
medians of 5 warm runs in one process, not a latency claim. Each probe ran with no network, gateway or
embedder:

```
env HOME=<throwaway> KIROCREW_HOME=<throwaway> KIROCREW_TELEMETRY=0 DO_NOT_TRACK=1 \
    OPENBLAS_NUM_THREADS=1 PYTHONPATH=<worktree>/src timeout 85 python3 <probe>.py <args>
```

**The synthetic store.** A generator writes every row through `VectorMemoryStore.write_lesson` (main's
own validation, 500-character caps and write-time dedup). It regenerates a row whose keyword set would
overlap an earlier row's by 45% or more, so the dedup (50% of the larger set) keeps every row. Two
stores come from one seed, with and without stored vectors.

- Sizes: 200 standing rules (140 taught by a person, 60 extracted, 163 with a NOT clause) and 1,500
  findings (median 354, total 515,525 characters). A rendered rule has median 355, p90 826, max
  1,001, total 82,368 characters. The first sentence of the rule part has median 86, p90 233, max 245
  (65 over 120, 45 over 160). With vectors, 1,526 of 1,700 rows carry a 1,024-number vector.
- Text: invented syllable nouns in English templates, so every rule names things no other rule names
  and every word-based lookup here is easier than on real text.
- Shape: rendered length is log-normal (median about 360, p90 about 820), capped at 500 characters a
  part; 40% of rules join one or two clauses onto the first sentence (110 to 260 characters); 85%
  carry a NOT clause of 25 to 45% of the rule's length. Vectors: 20 topic centres plus noise (cosine
  about 0.64 within a topic).

**The seam.** The prototype runs main's real `get_lessons_context` with the shipped budgets (rule block
37,000, findings 1,650, ceiling 200,000, ordinary cap 7,458) and the shipped defaults for
`rule_authority_order`, `lesson_fold` and `relevance_rule` (`enforce`). It replaces one function,
`lessons._with_topic_index`, where main already hands over the rule block, the ordered rule list and the
kept rows. Under `lesson_topic_index="shadow"` the prompt is byte-identical to `off`, so the seam sees
what an implementation would see. Variants: (a) today; (b) the topic index at `enforce`; (c) one line
per left-out rule in rule-block order, over headline lengths 80, 120 and 160 and room caps of 4,000,
8,000, 16,000 or none, or a 10, 20 or 30% share of the rule budget; (c+b) both; (d) every NOT clause
dropped when over budget; (e) the per-turn read for 20 left-out rules. Four runs: each store, with no
first message and with one naming three nouns of one topic.

**The loss test.** 40 of the 114 left-out rules, drawn with a fixed seed. A condition word is one of
`only`, `unless`, `before`, `after`, `when`, `if`, `until`, `except`. "Cut inside the sentence": the
headline was cut at N and a condition word sits in the cut-off rest of the first sentence. "In the next
sentence": the first sentence fit whole and the second holds a condition word. The test also opens each
sampled key through `memory_recall_open.open_global` (the store lookup behind `mode=open`) and runs
`VectorMemoryStore.recall` (the store side of `memory_recall` auto, cap 3,000) with the headline's
words. The rates follow the generator's template mix and do not transfer to real text.

**What was not measured.**
- Real text: word statistics, first-sentence lengths, where real rules put their conditions, real
  vectors and a real first-message embedding (hybrid ranking did not run, so the rule-block cut may
  differ). Every word-based reach number is an upper bound.
- Whether a model given headline lines opens the rule before acting, or acts on the headline. No
  model ran; the shadow and `enforce` stages exist to measure this.
- The prompt builder end to end: the probes call the store, not `context_assembly`. The refit path
  after protected content passes the ceiling, pinned memory and minimal-context starts were read in
  code, not run. Of `memory_recall mode=open` only its store lookup ran, and `open` under a memory
  provider that replaces or augments the store did not.
- The findings block under (c): the prototype splices the lines into (a)'s output. By
  `get_lessons_context`'s own formula it keeps its 1,650 characters at a 200,000 ceiling; a ceiling
  tight enough to make the two compete was not built.
