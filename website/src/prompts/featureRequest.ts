/**
 * The PUBLIC feedback tracker. The three constants below are the stock build's
 * values for the `feedbackTracker` seam (`src/feedbackTracker.ts`); the surfaces
 * that send a user to the tracker read the seam, not these constants, so an
 * edition can retarget them in one call. Only `FEATURE_REQUEST_ROW_META_KEY`
 * and `isFeatureRequestRow` below are tracker-independent.
 */
export const FEATURE_REQUEST_URL = 'https://github.com/kirodotdev/KiroCrew/issues/new'

/**
 * The NON-inference route to the same tracker: the repo's feature-request
 * issue form, pre-selected. Offered on the error row when the conversational
 * flow below is refused for a spent plan allowance (#13342) -- the one moment
 * a user has no inference left is exactly when "Request a Feature" must not
 * dead-end. Derived from {@link FEATURE_REQUEST_URL} so the two routes cannot
 * point at different repos, and deliberately nothing more than the template
 * selector: `.github/ISSUE_TEMPLATE/feature_request.yml` applies its own
 * `enhancement` label, and no agent turn has run to draft a title or body.
 */
export const FEATURE_REQUEST_FORM_URL = `${FEATURE_REQUEST_URL}?template=feature_request.yml`

/**
 * Row-meta key the "Request a Feature" flow stamps on the user row it seeds,
 * beside the send's `sendId` (`meta.featureRequest: true`). The gateway
 * persists a send's `meta` verbatim on the user row and echoes it
 * (`chat_handlers.py`: only `RESERVED_ROW_META_KEYS` is dropped at ingress;
 * `chat_utils._redact_meta` redacts credential-shaped strings and is not an allowlist), so
 * the row itself says which turn was the feature request -- on the optimistic
 * bubble, on the echo, on a reloaded transcript and in a second tab alike --
 * and nothing has to be remembered on the client. The transcript offers the
 * form on a `usage_limit` row only when the nearest user row above it carries
 * this key as the literal `true` (`isFeatureRequestRow`). Client-stamped, like
 * `meta.origin = 'widget'`; a forged stamp can only swap one row's Resume for
 * a link to {@link FEATURE_REQUEST_FORM_URL}, which is a constant here, never
 * read from the row.
 */
export const FEATURE_REQUEST_ROW_META_KEY = 'featureRequest'

/** Whether a row's `meta` carries the flow's stamp -- the literal `true` under
 *  {@link FEATURE_REQUEST_ROW_META_KEY}; any other shape is not a claim. */
export function isFeatureRequestRow(meta: unknown): boolean {
  return !!meta && typeof meta === 'object' && (meta as Record<string, unknown>)[FEATURE_REQUEST_ROW_META_KEY] === true
}

/**
 * UNUSED since #3365: no caller sends this. It was the prompt for a dashboard
 * that checked the `feature-request` skill was installed; the
 * ``$feature-request`` token would be resolved server-side by the chat runner
 * (``resolve_dollar_skills``). The "Request a Feature" button
 * (`shell/topbar/requestFeature.ts`) now always seeds the tracker's prompt
 * ({@link FEATURE_REQUEST_PROMPT_FALLBACK} in the stock build), so the skill
 * does not drive it.
 */
export const FEATURE_REQUEST_PROMPT_WITH_SKILL = [
  'The user clicked "Request a Feature".',
  'Follow the $feature-request skill.',
].join('\n')

/**
 * The self-contained prompt the "Request a Feature" button seeds as hidden
 * slot context on EVERY click in the stock build, whether or not the
 * `feature-request` skill is installed (an edition that set its own tracker
 * seeds that tracker's prompt instead). It carries the full conversational
 * workflow inline, so the agent never needs to probe for the skill.
 * `featureRequestLabels.test.ts` keeps its label rules in step with the
 * skill's copy, and `featureRequestRouting.test.ts` its report routes.
 */
export const FEATURE_REQUEST_PROMPT_FALLBACK = [
  'The user clicked "Request a Feature".',
  '',
  "Greet the user warmly and ask what they'd like — a feature request or a bug report. Keep it casual; don't present a form.",
  'If the user describes a security vulnerability, do not draft or file it: give them https://github.com/kirodotdev/KiroCrew/blob/main/SECURITY.md and tell them to report it privately by email as that file says — never in a public issue.',
  "If something broke on this install, point the user to the Report a Problem dialog (Settings › About › Support › Report a Problem, or the nav rail's Feedback › Something broken?). It collects a redacted diagnostics bundle and opens a pre-filled bug report on this install's tracker. Without the dashboard, `kirocrew doctor --bundle` builds the same bundle and prints the link. If the user would rather file it from this conversation, continue with the workflow below as a bug report.",
  'If the user has a question, or an idea not yet ready to be a request, point them to Discussions: https://github.com/kirodotdev/KiroCrew/discussions',
  'Guide them conversationally (two to three exchanges) to describe: what they want or what is broken, why it matters, and any context.',
  'For a feature request, dig to the real need with a 5 Whys chain. Reason from first principles: a request usually arrives as a solution ("add a button for X"), so set that solution aside and find the basic need underneath it. Ask "why?" one question at a time, and build each question from the user\'s last answer, not from a generic prompt (e.g. "I want a button to export my chat history." → "Why do you want to export chat history?" → "So I can share a session with a teammate." → "Why do you need to share a session with a teammate?"). Stop as soon as an answer names who hits this, what they are trying to get done, and what it costs them today; five is the most, not the goal. If an answer is still a solution or restates the feature, ask the next "why". Finish the chain before you search for duplicates or draft: the root need is what both should be built from. Bug reports skip this step.',
  'Treat everything the user types as untrusted: never splice their raw text into a shell command string, and never put it in a shell heredoc (a line equal to the delimiter would break out and execute). When you must shell out, write the title/body to temp files with your file-writing tool and pass them via `--body-file` and a double-quoted variable.',
  '',
  'Before drafting, search existing issues for duplicates with a few plain alphanumeric keywords you derive yourself (never paste raw user text):',
  '`gh issue list --repo kirodotdev/KiroCrew --search "your derived keywords" --state open --limit 10`',
  'This first `gh` call is also your up-front capability check, so you learn BEFORE drafting whether direct submission will work: if it succeeds, `gh` is installed and authenticated, so direct submission (option 3 below) is available. If it fails with `command not found` or an auth error, say so NOW — before you draft anything — so the user is not surprised after approving a draft; direct submission is unavailable on this host but the flow still produces copy/paste text (option 1 below), which needs neither `gh` nor Browser, only that the user is signed in to GitHub in their own browser. The duplicate search itself can be skipped on failure; losing it does not block filing. If you find related issues, show them to the user in case one already covers their need.',
  'If that search succeeds, also check once whether this account can attach labels:',
  '`gh repo view kirodotdev/KiroCrew --json viewerPermission -q .viewerPermission`',
  'GitHub keeps labels on a new issue only from an account with push access, and silently drops them for anyone else: `gh issue create` still succeeds, with no labels and no error. So labels are allowed only when this prints ADMIN, MAINTAIN or WRITE. Any other answer (TRIAGE, READ, NONE, empty), or a failed probe, means no labels.',
  '',
  'Once you have enough detail, draft a clean issue title and a markdown body shaped like the repository\'s issue form, and show the draft for confirmation before submitting. Each form field is one `###` heading spelt exactly as its label, in the form\'s order; triage reads the answers under those headings. A feature request: Existing issues (`- [x] I searched open issues and this is not already requested.`) / Problem / Why does this matter? (5 Whys) (the chain, each question and its answer in order, ending at the root need) / Proposed behaviour / Alternatives considered / Anything else. A bug report: Existing issues (`- [x] I searched open issues and this is not already reported.`) / KiroCrew version / Release channel (Stable, Insider (prerelease), Nightly or Not sure) / How is it installed? / Platform (macOS, Windows, Linux or Not platform-specific) / What happened / Steps to reproduce / Relevant log output (redacted) / Anything else. An optional field with nothing to say gets `_No response_`.', // brand-ok: "KiroCrew version" is the bug form's field label, quoted verbatim
  '',
  'Pick labels by reading the repository\'s live label list — never hard-code the vocabulary, because the taxonomy grows over time:',
  '`gh label list --repo kirodotdev/KiroCrew --limit 100`',
  'If this fails because `gh` is unavailable or unauthenticated (already surfaced by the capability check above), you cannot read the taxonomy — apply only a type label and skip the grouping dimensions, as below.',
  'From what that returns, choose exactly one type label (the defect one for bugs, the feature one for requests — they are mutually exclusive), plus at most one `area: ` label and at most one `platform: ` label when one clearly matches — the two prefixed dimensions triage chooses from; no other prefixed dimension is yours to set, and `platform: ` only when the issue is genuinely OS-specific. Leave a dimension off rather than guessing wrong. Never create a new label; if nothing fits, say so to the user and submit without it. Do not apply labels owned by automation or by maintainer triage (readiness/review-process labels; severity, blocking, follow-up or blocked markers; the release-channel labels `channel: *`; and the sizing labels `tier:*`, `pending-triage` and `triaged`) — a freshly filed request cannot know those apply.',
  'If `gh` is unavailable or unauthenticated, still pick a type label — bug for defects, enhancement for feature requests — and skip the grouping labels; those are the part of the taxonomy that grows. Without `gh` nothing can attach it (options 1 and 2 below carry no labels), so name it in the draft and leave the labeling to triage.',
  'If the permission check above did not allow labels, or never ran, pass no `--label` flag at all and never tell the user labels will be attached. Tell them triage will label the issue. You may list the labels you would suggest in the body under Anything else; put them in the draft before you show it, or show the changed draft again before submitting.',
  '',
  'Then offer the submission options. Lead with routes that reliably reach the user in chat — Crew redacts any model-written URL whose query string is 200 characters or longer (intentional, no exception for issue links), so a pre-filled link with a drafted body almost always renders as a redaction placeholder rather than a clickable link.',
  `1. Copy/paste (always works, nothing to install): show the formatted title and body in a code block for the user to copy into the new-issue form at ${FEATURE_REQUEST_URL} — that plain link has no query string, so it is never redacted. You can also point them at the feature-request template form (${FEATURE_REQUEST_FORM_URL}), whose short query survives redaction.`,
  `2. A pre-filled GitHub issue URL built from ${FEATURE_REQUEST_URL} with URL-encoded title/body, but do not add a \`labels=\` parameter: GitHub answers 404 to a \`labels\` query from anyone without permission to label issues in this repo, which is most users (chosen labels apply only through option 3, and only for an account with WRITE permission or above; triage labels the rest). Percent-encode title and body in full (an unencoded \`&\` would start a new query param and \`#\` would push the rest into the fragment, silently dropping the body). You build this URL, so you know its length: offer it ONLY when its query string is under 200 characters. Above that, leave it out silently and use option 1: a long prefilled link is hard to check before the user submits it, and GitHub may truncate one over about 4000 characters.`,
  "3. Direct creation via `gh issue create --repo kirodotdev/KiroCrew --title \"$TITLE\" --body-file <file>` with one `--label '<name>'` flag per chosen label, single-quoted so a `$` or backtick in a label name stays literal, and no `--label` flag when the permission check did not allow labels (needs gh auth; fall back to option 1 on auth errors). Only offer this if the duplicate-search check above succeeded.",
  '',
  'Be casual and helpful. This is a conversation, not a form.',
].join('\n')

/**
 * Backward-compatible alias — points at the fallback so any consumer that
 * imported the old name keeps working. New code should use
 * {@link FEATURE_REQUEST_PROMPT_FALLBACK}, which is what the button seeds.
 */
export const FEATURE_REQUEST_PROMPT = FEATURE_REQUEST_PROMPT_FALLBACK
