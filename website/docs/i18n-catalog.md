# Internationalization: authoring rules

The dashboard is translated. **Never hardcode a user-facing English string**, and
**never format a date, number, or sort order without naming a locale.** Both fail
silently: the string renders as English in every language, and the formatted value
follows whatever locale the browser happens to have.

This file is the authoring contract. The gate chain that enforces it (what
`npm run i18n:check` runs, what each check catches, and what a ratchet may
legally do) is in [`docs/ci/i18n-gates.md`](../../docs/ci/i18n-gates.md).

## Calling the translator

- **Inside a component body:** `const { t } = useTranslation()`, then `t('key')`.
  Preferred for new code, because it subscribes to language changes.
- **Anywhere a hook is illegal** (render callbacks, plain helpers, non-component
  modules): `import { i18nT } from '../i18n/t'`, then `i18nT('key')`. It reads the
  current language at call time but does not subscribe.
- **Never `import { t } from 'i18next'`.** `t` is a very common local identifier
  here (`.map(t => …)` over tabs, turns, tasks, themes), so a bare `t` gets
  shadowed and the call lands on a domain object instead.

### Stored text is a value, never a key

Text the dashboard did not write (a tool-step title built from the agent's
command, a question-card option, a reminder, a command-bar query, a name) goes
into a `{{placeholder}}` as an `i18nT()` or `useTranslation()` value, or
renders on its own with no translator call at all. It is never the key: i18next
would look it up, fill its `{{...}}` placeholders and resolve its `$t(...)`
references.

`i18nT()` and the `t` from `useTranslation()` keep text values away from
i18next: `initI18n()` wraps `i18next.t`, which both end in. It translates the
catalog string around an opaque placeholder and puts the value back afterwards,
so the value shows exactly as stored and i18next never parses it. Numbers,
booleans and i18next's own options (`count`, `lng`, `context`, ...) pass through
unchanged. Because options pass through, `defaultValue` is still parsed by
i18next: never put stored text in it. `i18n/literalValues.test.ts` pins the
behaviour.

`<Trans>` gives no such guarantee for `values`: it parses its translated string
as markup and fills `{{...}}` in every text node again, so a stored value can
become an element or have its placeholders filled. Stored text in a `<Trans>`
is a component's own child, never a value:
`components={{ mono: <code>{command}</code> }}` with `<mono/>` in the catalog
string.

One sentence family takes a value without a placeholder: the sign-in sentences
name `api.client.reauth_command` verbatim, and on a container gateway
`api/signInCommand.ts` replaces that command, as a whole, with the one the
gateway sends. A translation keeps its own `reauth_command` inside each of those
sentences; `ApiClient.coverage.test.tsx` pins it in every catalog.

`LanguageProvider` forces a re-RENDER of the tree on a language change, using
`cloneElement` (which defeats React's referential-equality bailout) rather than a
changing `key`. It deliberately does **not** remount, because a remount discards
in-flight component state (the theme-install URL input sits in the same Display
panel as the language picker, so a switch is exactly when a user would lose what
they typed). The consequence for `i18nT()`: a call in RENDER position re-resolves,
but a value baked into a `useMemo` whose deps exclude the language does not. Put
such a lookup behind a getter or a function, never inside the memoized value.

`i18nT()` caches its answers for the active language (`src/i18n/t.ts`): a call
without values, and a call whose values are all strings, finite numbers or
booleans, keyed by the key and those values (`count` and `context` included).
A call with any other value (an object, a function, NaN) goes to i18next
uncached. The cache is dropped on a language change, on any catalog change, and
whole once it holds 5000 entries.

### Settings registry labels

`scripts/settingsExtract.ts` resolves translated setting labels to English for
command-palette search and also stores their catalog key in the generated
registry. Keep both values: `useSettingHighlight` resolves the key in the active
locale before matching `data-setting-label`, while the palette deliberately
continues to index the stable English text. Run `npm run gen:settings` after
changing a setting label or its translation key.

That command writes **two** artifacts: the UI registry, and
`src/kiro_crew/docs/settings-registry.generated.json` — the agent-facing
enumeration bundled into the Python docs package, so the agent can answer "where
is that setting?" with a working deep link. Both are byte-matched against a live
extraction by `settingsRegistry.test.ts`, so regenerating is not optional. The
JSON is where the English-label problem becomes visible outside the dashboard:
each entry ships a prebuilt `route`, and that route highlights by
`key:<configKey>` wherever the control exposes one, precisely because the id form
resolves an English label against the rendered DOM and cannot match a translated
dashboard.

## Scope: the dashboard renderer

The catalogs and their gates cover the dashboard renderer. Electron main-process
and pre-dashboard chrome — the remote-crew prompt
(`electron/runtime/gateway/remote-crew-prompt.js`), the main-process message boxes
(gateway takeover, update and session-security dialogs), and the
Linux window-caption `aria-label`s (`electron/runtime/window/linux-captions.js`) — is
English-only, outside the catalogs and outside the i18n gates. Localizing it is a
separate product request.

## Catalog structure

Catalogs live in `src/i18n/locales/`:

| File | Owner |
|---|---|
| `en.json` | extracted by `node scripts/i18n-codemod.mjs` and also maintained by hand (the `apps.<id>.manifest.*` blocks, feature namespaces such as `settingRef`). Add keys by hand or with `--merge`. A bare full run rebuilds the catalog from the sources, and the codemod refuses it when it would extract under three-quarters of the keys the catalog holds. |
| `en.manual.json` | hand-authored English the codemod does not extract, for example the language picker's own labels and the welcome view's strings (`en.json` keeps an empty `welcomeView` shell). |
| `<tag>.json` | one per translation. Its key set must match the English key set exactly. |
| `en-XA.json` | generated pseudolocale, dev-only. Not a language. |

Shipped languages, ordered by global speaker count (which is also the picker
order): `en`, `zh-CN`, `hi`, `es`, `fr`, `bn`, `pt`, `ru`, `de`, `ja`, `tr`, `ko`, `it`, `uk`.

**Right-to-left languages (Arabic, Urdu) are intentionally not shipped.** The
layout is built from physical-direction utilities (`pl-*`, `left-*`, `text-left`)
and unmirrored directional icons, so an RTL catalog would render correct text in a
visibly wrong shell. Adding one needs `dir="rtl"` plus a logical-property
conversion (`ps-*`/`pe-*`, `start-*`/`end-*`) first, not just a catalog.

Content direction is independent of the interface language. Hebrew and mixed-script
chat prose, titles and drafts use local automatic direction inside the English
shell. Markdown preserves authored `dir`/`lang` attributes; technical code and paths
retain LTR isolation. This does not register a Hebrew interface locale or change
the document direction. The renderer and composer contract is in
[frontend-conventions](frontend-conventions.md).

Adding a language is a **data change**: no component changes. A left-to-right
language takes these edits, all in one commit:

1. `locales/<tag>.json`, with the same key set as `en.json` plus `en.manual.json`,
   produced through `scripts/i18n-shard.mjs` and `scripts/i18n-translate.mjs`
   (`emit`, fill the shards, `verify`, `merge`) after its style guide
   `src/i18n/style/<tag>.md` exists, so every rendered prompt carries it.
2. One entry in `SUPPORTED_LANGUAGES` (`src/i18n/languages.ts`).
3. One line in `AUTHORED_CATALOGS` (`src/i18n/catalogs.ts`, the module that owns
   every static catalog import; `src/i18n/all.ts` is the eager entry that registers
   them all up front, used by the catalog tests and the crew-companion / Mochi app
   windows).
4. One line in `AUTHORED_LOADERS` (`src/i18n/lazy.ts`, the browser entry `main.tsx`
   boots through, which loads a catalog on demand), and the code in
   `CATALOG_CHUNK_BUDGETS` (`scripts/check-bundle-size.mjs`) for its chunk.
5. The backend mirrors: `_UI_LANGUAGE_CATALOGS`
   (`src/kiro_crew/context_assembly/output_contract.py`), the per-language labels
   in `src/kiro_crew/dashboard_frame.py` (`_MISSING_LABELS`, `_STALE_LABELS`), and,
   when the language is also a reply-language choice, `PREFERRED_LANGUAGES`
   (`src/kiro_crew/config/sections_dashboard.py`) with the change-card values in
   `src/kiro_crew/change_card_catalog_plans.py`. Each has a drift test that names it.
   A space-separated language also gets its question words in `_LOCALE_STOPWORDS`
   (`src/kiro_crew/ui_index_match.py`), which `find_ui` drops before it measures
   coverage.
6. The authored-catalog cap in `src/i18n/catalogParity.test.ts`; then
   `npm run gen:ui` regenerates `src/kiro_crew/docs/ui-index.generated.json`.
7. The per-locale test arrays that hold every shipped catalog to a sentence or
   label check (`src/test/ChatWholeMessageJoins.i18n.test.ts`,
   `src/test/SettingsWholeMessageJoins.i18n.test.ts`,
   `src/test/SubagentProgressBar*.i18n.test.tsx` and their siblings; find them
   with `git grep -nE "'hi'.*'bn'|'bn'.*'hi'" -- src`), and the shipped-language
   lists in this doc, `docs/system-specs/modules/config.md` and
   `docs/ci/i18n-gates.md`.
8. The script and quote tables, when the language needs them. No test catches a
   missing row, so check them by hand: a language written in a non-Latin script
   joins `expectedScripts` (`src/utils/toolLabel.ts`), or the dashboard hides every
   tool-call purpose written in it, and `TARGET_SCRIPTS`
   (`scripts/lib/passthrough-checks.mjs`); `QUOTE_PAIRS` and
   `OPERAND_QUOTE_PAIRS` (`scripts/lib/qa-checks.mjs`) when the language does not
   quote with `“…”`, and `EXCALIDRAW_LANG` (`src/components/SketchDialog.tsx`) when
   Excalidraw ships the language.

The parity tests generate their cases from `SUPPORTED_LANGUAGES` and read catalogs
from the `CATALOGS` map in `src/i18n/catalogs.ts` (the map registration is fed
from), so a new language automatically gets its
key-parity, placeholder-preservation, and no-empty-value coverage, and
`src/i18n/lazy.test.ts` pins `AUTHORED_LOADERS` against the same map. Miss one of
the edits and CI fails naming the gap; it cannot silently ship as English. There
is **no allowlist**, so every language lands in the same commit. That is what makes
each new language add marginal cost to every subsequent i18n change.

When a catalog chunk fails to load in the browser, the language does not switch:
`ensureCatalog` resolves `false`, `changeLanguage` leaves i18next on the language
it already renders, and the next request for that language fetches again. At boot,
`main.tsx` switches i18next back to English before the first render when the stored
language's chunk fails, so `i18next.language` never names a language the store
cannot render; `LanguageProvider`'s mount effect then retries the stored language.

Three code lists answer three different questions, and conflating them is a real
bug (registering the pseudolocale made `en` ambiguous, so `en-GB` stopped
resolving confidently to `en`):

- `SUPPORTED_CODES`: what the runtime can resolve when asked explicitly.
- `DETECTABLE_CODES`: what a browser `Accept-Language` tag may resolve to.
- `PICKABLE_LANGUAGES`: what a user may choose in the UI.

**Do not pin a test fixture to a language you might later ship.** An assertion
like "`fr` is unsupported, so it falls back" silently inverts the moment French
ships. Use a language the project has no plans for for negative cases, and derive
positive cases from `SUPPORTED_CODES` so a new language is covered automatically.

## The product name is an interpolation variable

Catalog values never hardcode the displayed product name. They interpolate
`{{productName}}`, which `initI18n()` supplies to i18next as
`interpolation.defaultVariables` with the stock value `Kiro Crew`, so the stock
build renders exactly what a literal would. The indirection exists for
downstream editions: overriding one variable rebrands every catalog string,
instead of forking every locale file through every upstream sync (see
[extension-seams](extension-seams.md)).

A catalog-wide test in `productName.test.ts` pins that no value outside the
exceptions below carries the literal.

Authoring rules that follow:

- **New copy naming the product writes `{{productName}}`, not the literal.**
  A translation must carry the same placeholder — `catalogParity.test.ts`
  placeholder parity fails the catalog that drops it.
- **The `apps.<id>.manifest.*` keys are the deliberate exception.** They must
  stay byte-identical to the Python-side `app.json` prose (`[manifest-sync]`
  is a hard zero), so they keep the literal English name.
- **Attribution and data-egress copy keeps the literal too.** A string whose
  referent does not change with an edition must not interpolate the name:
  `app.star_kirocrew_on_github` wraps a hardcoded upstream repo URL, and the
  survey (`components.sessionPulseSurveyCard.email_disclosure`) and install
  receipts (`privacyDisclosure.installReceiptTitle`,
  `privacyDisclosure.installReceiptBody`, `privacyDisclosure.installReceiptFields`) name the recipient of data
  sent to hardcoded upstream endpoints. Interpolating those would make an
  edition misattribute a link target or where user data goes.
- **Wire-format identifiers keep their unspaced literal.** The generated
  Slack app name (`KiroCrew-{{alias}}`) and the webhook signature headers
  (`X-KiroCrew-Timestamp` / `X-KiroCrew-Signature`) are fixed by the backend,
  so the UI must spell them exactly whatever the edition renders elsewhere.
- **A call-time variable of the same name wins** over the default, per
  i18next's merge order — useful when a string names a *different* crew.
- German compounds hyphenate through the placeholder
  (`{{productName}}-Katalog`), matching how the literal compound was written.

`setProductName()` (exported beside `initI18n`) is the edition override. It
must run before `initI18n()`; the edition composition root is imported first
in `main.tsx`, so that ordering holds by construction. A late call throws in
dev rather than half-applying; in production it returns silently rather
than crash the shell.

## Counts: never concatenate a plural suffix

**Never append a plural marker outside the translate call.** This is a bug:

```tsx
// WRONG: renders 会话s, 3 sesións, এজেন্টs
{n} {i18nT('pages.overview.memoryTab.session')}{n === 1 ? '' : 's'}
```

The `s` is added *outside* the call, so no catalog value can fix it. English
plural rules are also not universal: Russian needs 4 forms, Spanish 3, Chinese 1.
Pass the count and let i18next pick the form via `Intl.PluralRules`:

```tsx
// RIGHT
{i18nT('pages.overview.memoryTab.session', { count: n })}
```

The count goes *inside* the string (`"{{count}} sessions"`) so a translation can
place the number where its grammar requires. Add one catalog key per category the
language actually has (`_one` / `_other`, plus `_few` / `_many` where needed).
Each language is checked against its OWN plural categories, so a missing or
unreachable form fails.

`scripts/i18n-plural-codemod.mjs` performs the conversion and maintains
`src/i18n/pluralKeys.json`, the registry of pluralized keys. Run it with `--check`
to verify none crept back in. Which keys are plural comes from that registry,
never from sniffing a `_one` / `_other` suffix, because real copy ends in those
words (`panel_to_add_one` is "panel to add one.").

A **fully hardcoded** literal commits the same defect with no `i18nT` in it,
in any of four spellings:

```tsx
// WRONG for the same reason — the plural form is chosen in JS, in English
aria-label={`Retry ${n} failed subagent${n > 1 ? 's' : ''}`}   // template glue
<span>{n} agent{n > 1 ? 's' : ''}</span>                        // JSX-text glue
const label = 'agent' + (n > 1 ? 's' : '')                      // concatenation
const word = n === 1 ? 'category' : 'categories'                // whole words
```

`--check` counts all of these too (`[plurals-hardcoded]`), against a ceiling that
fails only when the class grows: the frozen sites each need a new catalog key, so
they are converted by hand and the ceiling ratchets down with them.

## One key, one meaning

**Never reuse a key across two grammatical roles.** English collapses distinctions
other languages keep, so a shared key forces a translator to guess:

- `schedulePage.type` was both a table column header (the noun "Type") and the
  imperative verb in "Type `delete` to confirm". es/pt/ru picked the noun and
  broke the instruction; zh-CN/hi/bn picked the verb, so the column header read
  "please enter". The verb is its own key now, `type_token_to_confirm`.

If a value's part of speech is not obvious from the key, **put it in the key**.

## No reassurance lines

This is one case of the wider rule in
[frontend-conventions § UI copy](frontend-conventions.md#ui-copy-show-dont-describe),
which also caps an English value at 40 words.

**Every line must tell the reader something the control, title or state does
not.** A sentence like "Nothing is sent until you press send", "Nothing changes
until you install" or "Nothing is created until you confirm" fails that test: the
button is right there, and pressing it is the only way anything happens. Delete
the sentence. When the action has a consequence the reader cannot infer, state
that consequence directly instead ("Billable.", "the instance keeps running and
billing until you delete it in AWS").

`src/i18n/noReassuranceCopy.test.ts` fails on any English catalog value with
"nothing … until you" (or "none of them … until you") inside one clause. When you
remove such a sentence, remove the matching sentence in every locale too; never
write new translated text for it.

## Error lines say what to do

A person who sees an error is already annoyed, and every extra word they must
read tires them more. An error line is short, to the point, and tells them what
to do.

**An error or failure line opens with what the reader does next**, in one
sentence: "Turn on MCP sign-in by Kiro Crew, then press Connect again." Name a
cause only when the reader cannot see it and needs it to choose what to do.

- Do not restate what the screen already shows: nothing opened, the action
  failed, it is not connected.
- No "X, so Y": a cause clause, then ", so" and a result. "Gmail did not ask for
  a sign-in, so nothing was connected." is the shape to avoid.
- No prefix that carries nothing ("Action failed:", "Error:") in front of a line
  that already says what to do.
- Never raw codes, exception text, or a bare "Something went wrong".
- A state the person fixes by turning something on (a setting that is off, a
  step not done yet) is not a failure and does not show as a red error
  ([rfc-error-notice-impact](../../docs/request-for-change/rfc-error-notice-impact.md),
  see its Non-goals on states that did not fail). Where the page can know it before the press, offer the action
  before the person fails, not after.

When the reader can do nothing, one plain sentence says so; do not invent an
action.

`src/i18n/noSoErrorCopy.test.ts` fails on an English error or failure string (a
key naming an error, a failure or something unavailable) with ", so" after a
clause. The strings that had the shape when the test landed are listed in
`src/i18n/noSoErrorCopy.baseline.json`; that list may only shrink. When you
rewrite one, delete its key from the list.

## Destructive-confirm operands must be quoted

A confirm string that interpolates a user-supplied name without quotes lets an
ordinary-word name blend into the sentence: a pet named "Everything" produced
"Reset Everything?", indistinguishable from a sentence about resetting
everything.

**Quote the operand in every authored catalog**, using that locale's pair from
`OPERAND_QUOTE_PAIRS` in `scripts/lib/qa-checks.mjs` (curly doubles in English,
guillemets with U+202F in French, `„“` in German, `「」` in Japanese, and so on).
ASCII `"{{name}}"` is not enough.

`src/i18n/destructiveConfirm.test.ts` is the convention detector, not an
allowlist you can forget to extend:

- every key whose **name** matches `/confirm/i` and whose English value
  interpolates a placeholder is swept in automatically and must quote its
  operand in every catalog, **or**
- listed in `CONFIRM_OPERAND_KEY_EXEMPTIONS` with a reason (the
  kind-word forms, where "template" / "crew" already sit next to the name), **or**
- interpolate **only** placeholder names in `EXEMPT_CONFIRM_PLACEHOLDER_NAMES`
  (numerals, closed-set schedule fragments, version ids, and system error
  text — they cannot parse as prose). The set lives next to the pin; do not
  restate it here.

A new confirm key with `{{name}}` and no kind word fails CI until it is quoted
in every catalog; it needs no edit to the test. `QUOTED_OPERAND_CONFIRM_KEYS`
holds only the confirm prompts the sweep cannot see because their names do not
match `/confirm/i` (`…_title`, `delete_x`, `make_x_live`), and a key the sweep
already reads fails if it is also listed there. The glyph check requires
**every** non-exempt placeholder in a checked key to be wrapped, not merely one
of them.
After changing English, regenerate `en-XA.json` with `npm run i18n:pseudo`.

**A literal token the user must type must never be a catalog value.** Keep it a
code constant (`BULK_DELETE_TOKEN`), or translating it makes the action impossible
to complete. A test pins that the constant exists, that the comparison is against
it, and that the UI renders it verbatim in a `<code>` element.

**Never dedupe translation work by English value alone.** The corpus is thousands
of keys with materially fewer distinct English strings, so translating each unique
string once is tempting, and it silently merges keys whose shared English word
carries two meanings. Adding de and it that way collapsed `Open` (the verb versus
an issue status), `Review` (verb versus noun), `Plan` / `Schedule` (button versus
label), and `Type`. Only one of those was caught by a test; the rest surfaced in an
audit. If you dedupe, afterwards **diff each duplicate group against the
already-shipped catalogs**: where several existing languages chose different words
for one English string, English is hiding a distinction and the merged value is
wrong.

## Built-in app copy comes from Python, and is localised without touching it

An app's `displayName`, `description`, `highlights[]`, `useCases[]`,
`configuration[]`, and `ui.pages[0].label` live in
`src/kiro_crew/apps/builtins/<app>/app.json` on the **Python** side, and the App Store
components interpolate them raw. So they were English in every locale, and the nav rail
read `Mochi` while that app's own page header was translated.

`src/components/appstore/appManifest.ts` holds `APP_MANIFEST_KEY`: one entry per
built-in id, mapping each field to a catalog key under `apps.<camelId>.manifest.*`.
Render through its resolvers — `appDisplayName`, `appDescription`, `appPageLabel`,
`appHighlights`, `appUseCases`, and `appConfiguration` — never off the raw record.

**It is additive on purpose: `app.json` keeps its English.** The obvious design is VS
Code's, a `%key%` placeholder inside the manifest, and it was rejected because it
*replaces* the English. `kirocrew app list` prints `displayName` straight to a terminal
with no catalog, and `ui_language_tag()` returns `''` whenever the user is on "follow the
browser" — so resolving there would mean a second localisation stack in Python plus a
request locale the backend does not have. Keeping the manifest untouched leaves every
catalog-less consumer correct **by construction** rather than by a fallback.

The price is two copies of the same English, and `scripts/check-app-manifest-sync.mjs`
is what makes that safe. It is a hard zero: it derives the expected keys from each app
id and fails if one is missing from `en.json` or holds anything but the manifest's own
prose, byte for byte.

**Adding or editing a built-in — the order that avoids a red build:**

1. Edit `app.json` (or add the app under `builtins/<dir>/app.json`).
2. Add the matching keys to `locales/en.json` under `apps.<camelId>.manifest.*`
   (`display_name`, `description`, `page_label`, `highlight_1..N`,
   `use_case_1..N`, `configuration_1..N`) with values **identical** to the manifest.
3. Add the entry to `APP_MANIFEST_KEY`, with one key per `highlights`, `useCases`,
   and `configuration` item.
4. Translate into every other shipped catalog — `catalogParity.test.ts` is all-or-nothing.
5. Run `npm run i18n:check`.

Two traps worth knowing before you debug them:

- **These keys are NOT covered by `[key-refs]`.** The resolvers read
  `i18nT(k.displayName)` off a local, which `check-i18n-keys.mjs` cannot follow — it
  reports six call sites for `appManifest.ts` under the report-only `[dynamic-keys]`. Key existence
  is proved by `[manifest-sync]` instead. Do not read a green `[key-refs]` as coverage
  here.
- **A list-field length mismatch falls back by design.** `appHighlights()`,
  `appUseCases()`, and `appConfiguration()` return the manifest's full English list
  rather than truncating it. `src/test/appManifest.test.ts` pins the table lengths;
  `[manifest-sync]` pins the English catalog counts and values.

Third-party apps are deliberately out of scope: their copy is their author's to
translate, so they fall through to whatever the manifest supplied. That fallthrough is
also a **trust boundary** — `keysFor()` resolves only when `_registry` is absent AND
`origin === 'builtin'`. The two checks block different records: `_registry` (attached
server-side, not forgeable by index content) blocks a registry row that reuses a built-in
id, even when install-state enrichment lends it `origin: builtin`; `origin` blocks an
installed third-party record, whose detail payload carries no `_registry`. Both are
required. Same ordering as `sourceLabel()` and `isVerified()` in
`src/components/appstore/types.ts`.

A bell note the gateway writes follows the same additive rule: the note keeps its
English, and names its copy with `NotificationPayload.i18n`, which `noteText`
(`components/notifications/notifMeta.tsx`) resolves through two `as const` maps to
keys under `components.notifications.systemNote`. Give a new producer an entry in
both maps (when the body is the user's own text, as for `heartbeat_result`, the title
map alone plus its branch in `noteText`, which shows the stored body), keys in
`en.manual.json` whose English matches the note's, and a translation in every other shipped catalog; a body
that repeats a transcript row's sentence maps to that row's `pages.chat.gatewayNotice`
key instead of a second copy. The spec is `docs/system-specs/modules/app-notifications.md`
§ Localized copy.

A Discover editorial card's curator copy follows it too: the published editorial
document keeps one English title and blurb per card, and
`components/appstore/editorialCopy.ts` maps each one's exact English to a key under
`components.appstore.editorialCopy`. A card is translated only when the table knows
every field it carries; otherwise it renders as published, so a reworded field never
shows a stale translation. When the catalog publishes a new collection or rewords
one, add its English to `EDITORIAL_COPY_KEY`, the keys to `en.manual.json` with the
same English, and a translation in every other shipped catalog. The decision is
`docs/decisions/2026-11-23-a-discover-cards-curator-copy-reads-in-the-dashboard-language-when-known.md`.

A curated feature tip follows it too. `src/kiro_crew/data/tips_curated.json` keeps its
English, and `src/utils/curatedTips.ts` maps each tip id to keys under
`components.tipCard.curated` (`<id>_title`, `<id>_body`, `<id>_action`) in
`en.manual.json`, which `TipCard` and the Settings tip list resolve through
`localizedTip`. A tip shows the catalog copy only while the server sends, in every
field, the English that copy holds, so an edition's tip pool or a generated tip that
reuses a curated id keeps its own text. To add or edit a curated tip: edit the JSON,
give `en.manual.json` the same English (`{{productName}}` for the product name), add the
id to the title and body maps (and to the action map when the tip has a button), and
translate into every other shipped catalog. `src/test/TipCard.test.tsx` fails while a curated
tip has no copy, its two English copies differ, or the catalog keeps copy for a tip the
JSON no longer has.

## Formatting follows the app language, not the browser

`d.toLocaleDateString()`, `d.toLocaleDateString([])` and
`d.toLocaleTimeString(undefined, { … })` all mean the same thing: **format in the
host locale**. They ignore the language setting entirely. `LanguageProvider` sets
`<html lang>`, but `<html lang>` has no effect on `Intl`, so a dashboard running
in Chinese on an en-US browser renders an American date inside Chinese UI.
`a.localeCompare(b)` has the same flaw for ordering: the sort order of a list of
names silently depends on the browser.

Route it through `src/i18n/format.ts`. That module is the **seam**: the only place
allowed to resolve a locale, and it reads the active language per call, so a
language switch takes effect without a remount. It resolves
`i18next.resolvedLanguage` (what i18next actually selected after fallback) rather
than the requested tag, so the UI text and the dates around it cannot disagree.

```ts
import { fmtDate, fmtRelative, compareText } from '../i18n/format'

fmtDate(iso)                 // not new Date(iso).toLocaleDateString()
fmtRelative(ts)              // not a hand-written "3d ago"
names.sort(compareText)      // not (a, b) => a.localeCompare(b)
```

Each helper carries its own preset, and the options type omits the field the preset
owns: `fmtDate` is already `dateStyle: 'medium'`, so use `fmtDateFields(value, { … })`
when you need explicit components instead.

Available: `fmtNumber`, `fmtPercent`, `fmtCurrency`, `fmtUnit`, `fmtDuration`,
`fmtCompact`, `fmtBytes`, `fmtDate`, `fmtTime`, `fmtDateTime`, `fmtDateNumeric`,
`fmtTimeNumeric`, `fmtDateTimeNumeric`, `fmtDateFields`, `fmtWeekday`,
`fmtRelative`, `fmtList`, `fmtCredits`, `collator`, `compareText`, plus
`activeLocale` and `toDate`.

Bounded-monitor evidence follows the same seam. Probe, wake, agent-turn, token,
provider-error, cadence, and budget values pass through `fmtNumber`; probe
deadlines pass through `fmtDateTimeNumeric`. The catalog keeps these usage lines
label-first (`"Probes: {{count}}"`) because `count` is already formatted text and
may also be the translated unknown-state label, so it must not be used as an
i18next plural selector. Human-readable monitor statuses are catalog values in
all shipped locales. Provider classifications, scheduler decisions, terminal
reason codes, and target URLs are machine or user data instead: render them with
`translate="no"` and never add their open-ended values to the catalog.
Bounded-monitor validation formats the backend minimum and maximum before passing
them to the field-specific catalog message. The pull-request example translates
only its local “e.g.” prefix; the URL remains byte-identical under the catalog's
do-not-translate URL rule.

**Naming a locale IS the opt-out**, which is why there is no allowlist file:

```ts
d.toLocaleDateString()                  // finding
d.toLocaleDateString([])                // finding: 2 args, still the host locale
d.toLocaleTimeString(undefined, opts)   // finding
a.localeCompare(b)                      // finding
d.toLocaleDateString('en-US', opts)     // allowed: the pin is visible to a reviewer
a.localeCompare(b, 'en-US')             // allowed
a < b ? -1 : 1                          // allowed: byte order, not matched at all
```

A machine-parse site (an ISO timestamp sort, a filesystem path sort, a value fed
to `Date.parse` on the other side) states its pin **in the code**, not in a
registry a reviewer has to go look up.

### An order two readers must agree on is a byte order, not a collation

The sidebar's **By name** folder order is the standing example, and a deliberate
one. `naturalNameCompare` in `src/utils/folderTree.ts` and `_chat_folder_natural_key`
in `src/kiro_crew/mcp_dashboard_folder_tree.py` sort the same way, operation for operation:
only ASCII `A`-`Z` is case-folded, runs of ASCII digits compare by value
(`01.` < `02.` < `10.`), and every other character compares by UTF-16 code unit.
Not `compareText`, not `Intl.Collator`, not Python's `locale.strxfrm`.

The reason is parity, not indifference to locales. Two readers draw this list: the
browser, and the `chat_folder_tree` MCP tool an agent reads before it picks a
`before`/`after` anchor for `chat_folder_move`. If the two disagree on the sequence,
the anchor lands in the wrong gap and the person watches a folder move to a place
nobody chose. A locale collation on either side carries its own Unicode and CLDR
tables, versioned with the browser or the interpreter, so the two would agree only
by luck and drift apart on upgrade; the ASCII fold and code-unit order are the
one comparison both sides can perform identically without a table. The shared
fixture `test/fixtures/chat_folder_sibling_order.json` runs against both
implementations, so the agreement is checked, not assumed.

What this costs, knowingly: non-Latin and accented names sort by code unit, not by
their language's alphabet — `é` after `z`, Cyrillic after Latin, `ß` and `İ`
uncased — and mixed-script trees interleave by code point. A report that a
non-Latin tree "sorts wrong" is this tradeoff, not a bug; the answer is not to
switch one side to a collator. Changing the order means changing BOTH comparators
and the shared fixture in one commit, and accepting that a collation the agent's
side cannot reproduce byte for byte reopens the anchor problem. `Custom` (the
stored positions) remains the order for anyone whose names the byte order serves
badly.

Two things a source scan cannot see: a pinned locale can still be the *wrong*
locale, and `toFixed` / `String(n)` / `join(', ')` are not locale-aware APIs at
all, so nothing syntactic detects them. Do not hand-format numbers: Latin digits
are wrong for `bn`, and for `ar-EG`, `ar-SA` and `fa` if they ever ship.

`fmtDuration` takes the parts **already split** by the caller, deliberately. Every
duration surface has its own granularity rule (a log row drops to `ms` under a
second, a tab pill floors at "under a minute"), and those are product decisions,
not formatting ones. It joins with `Intl.ListFormat` `type: 'unit'` rather than a
hardcoded space, because narrow unit lists are space-joined in en/ru/fr,
comma-joined in de, and joined with NOTHING in zh. `Intl.DurationFormat` would do
all of this in one call and is deliberately unused: it is `undefined` on the
Node 22 floor.

zh-CN's style guide asks for one space between a digit and a Chinese character,
and CLDR's zh-CN `short` and `long` unit forms do not have one (`6小时`). So in
zh-CN, `fmtUnit` puts a U+00A0 between the number and the unit for those two
widths (`6 小时`), and `fmtDuration` puts a plain space at each joint between
parts (`1 小时 30 分钟`). `narrow`, the tight-chrome width, keeps CLDR's closed
`6分钟38秒`, and no other locale is changed. A zh-CN catalog line that takes a
sentence-width duration spaces it from an adjacent Chinese character itself
(`超过 {{duration}}`).

`fmtCompact` changes rendered WIDTH per locale (zh abbreviates on 万, de has no
short form at these magnitudes), so a caller in tight chrome should confirm the
container tolerates it.

## Script fonts: keep the aliases first

`src/styles/font-faces.css` declares `@font-face` aliases carrying `unicode-range`
for Han, Kana, Hangul, Devanagari and Bengali; `src/styles/design-tokens.css`
collects them into `--script-fallbacks` and
`--script-fallbacks-mono`, and puts **that token first** in `--font-body` and
`--mono`. The range restriction is what makes this safe: the aliases are never
consulted for Latin or general punctuation, so they cannot change Latin metrics
or leading, and they are a no-op when the named face is not installed.

The `:root` tokens carry only the non-Han script aliases (Devanagari, Bengali).
Regional Han faces are scoped with `html:lang(zh-CN)`, `html:lang(ja)`, and
`html:lang(ko)` so untagged CJK in an English UI reaches the browser/OS
locale-aware cascade instead of being forced through Simplified Chinese glyph
forms. A bare `:lang(zh)` is not used: it also matches Traditional tags
(`zh-TW`, `zh-HK`, `zh-Hant`). Under `html:lang(zh-CN)` the tokens switch to
`KC Han Fallback` and `KC Han Mono Fallback`; under `html:lang(ja)` they switch
to `KC Japanese Fallback` and `KC Japanese Mono Fallback`, whose ranges include
Kana as well as shared ideographs; under `html:lang(ko)` they switch to
`KC Korean Fallback` and `KC Korean Mono Fallback`, whose ranges add the Hangul
syllable and Jamo blocks. Keep every other locale's aliases out of these tokens:
if the named face is unavailable, the browser must reach its language-aware
fallback for that script instead of being forced through a foreign Han alias —
which for Korean cannot draw Hangul at all. The rules set only the fallback
tokens: `--font-body` / `--mono` already resolve `var(--script-fallbacks)` on
`<html>` (`:root` and `useZoom`), so document language updates both stacks
without redeclaring them. Content `lang=` inside an English document is not
wired; there is no in-repo producer of those attributes yet.

**Do not reorder those stacks or drop the token when adding a family.** Moving a
Latin family in front silently returns zh-CN, ja, ko, hi and bn to whatever the
platform picks for a missing glyph. A test pins the `:root` tokens, every
declaration site (including the theme blocks, which redeclare both), the
`html:lang(zh-CN/ja/ko)` overrides, and the ordering. The one exception is the
rich-text composer (`[data-lexical-composer]`): Lexical keeps a U+200B after an
open IME composition and an alias has no space glyph to draw it with, so
`src/styles/chat-transcript.css` lists the bundled Latin face ahead of the
aliases there. No character that paints changes face, because the Latin faces'
ranges overlap no alias range; `src/i18n/composerImeFonts.test.ts` pins those two
stacks, which the ordering test does not read.

**No letter-spacing under a Hindi or Bengali UI.** Devanagari and Bengali hang
each word from one headline stroke and join letters into conjuncts, so
letter-spacing pulls a word apart (or crowds it, when negative). One rule in `src/styles/content-fit.css`
puts letter-spacing back to `normal` under `html:lang(hi)` and `html:lang(bn)`, on
every `tracking-*` utility and on each class that sets letter-spacing in a
stylesheet. A new stylesheet class that tracks text joins that rule's list;
`src/i18n/scriptLetterSpacing.test.ts` fails until it does. The rule matches by
class, not `*`, because xterm's DOM renderer aligns its cell grid through
inherited letter-spacing.

## Translating the corpus

Shard the work rather than doing one pass. `node scripts/i18n-shard.mjs split <dir>`
writes flat key-to-value shards. Keep shard dirs OUTSIDE the worktree, because a
dirty tree blocks worktree pruning.

`split` also writes `shard-NN.context.json` beside each shard, carrying the
translator context from `src/i18n/en.context.json` for the keys in that shard.
**Read it before translating the shard.** It is the only thing that tells you `KB`
is kilobytes and not "knowledge base", that `K` is a keyboard key you must leave
alone, and that `Run` is the verb. If a short or ambiguous string has no entry, add
one to `en.context.json` rather than guessing twice. `split` warns and emits no
context files when the sidecar is missing.

The sidecar's `entries` stay in key order: add a new entry where its key sorts,
never at the end. Each addition then changes its own lines, so two branches that
each add one merge without a conflict unless their keys sort next to each other.
`npm run i18n:context:sort` puts the entries in order, and `contextSidecar.test.ts`
fails on an entry out of order.

A branch that appended its entries at the end conflicts with the key order once.
Take main's side of the file and replay the branch's own entry changes onto it.
During `git rebase origin/main`, from the repository root:

```bash
git checkout --ours website/src/i18n/en.context.json &&
  npm --prefix website run i18n:context:sort -- --replay REBASE_HEAD &&
  git add website/src/i18n/en.context.json
```

During a merge of main, main's side is `--theirs`, and the replay takes the
branch's range: `--replay "$(git merge-base HEAD MERGE_HEAD)..HEAD"`.

If main changed an entry, or the `_comment`, that the branch also changed, to
something else, the replay keeps main's value for it, names each such key with
both values and exits 1, so the `git add` does not run and the file stays
unmerged. Set each one to the value it should have, then add the file.

**Reassemble with `node scripts/i18n-translate.mjs merge <baseDir>`, never with
`i18n-shard.mjs join`.** `join` rewrites the catalog from shards keyed off the
**English** corpus, so any form the locale has and English does not is silently
dropped: a measured round trip removes over a hundred lines from `ru.json` and
dozens of keys from each of es, fr, pt and it, all `_few` / `_many` CLDR plural
forms. It also cannot accept the locale-specific plural keys `emit` asks for,
because it validates against the English key set. `merge` is insert-only by default
and preserves both. Never hand-assemble a catalog either: `merge`'s fail-closed
checks are what stop English text shipping disguised as a translation.

`i18n-translate.mjs` is the whole pipeline, and it is deliberately offline. It
writes prompts and validates answers, but sends nothing:

| Command | Does |
|---|---|
| `plan [pathPrefix]` | what still needs translating, read from `untranslated-baseline.json` |
| `emit <baseDir> [--locales=a,b]` | writes one prompt per (locale, shard), including the plural forms that locale requires |
| `verify <baseDir> --locale=<tag>` | every rule that can be decided mechanically. Run it before `merge` |
| `merge <baseDir> [--overwrite]` | insert-only reassembly |

Per-language style guides live in `src/i18n/style/<tag>.md`, each with a test that
holds the shipped catalog to it.
