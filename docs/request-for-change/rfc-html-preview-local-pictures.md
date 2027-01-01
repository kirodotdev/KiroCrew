---
title: Local pictures in the HTML file preview, approved per report
summary: "Nothing built; it changes no code. Answers [#47480](https://github.com/kirodotdev/KiroCrew/issues/47480); a maintainer ruling is requested. Verified at `140c7d8e74`: `HtmlViewer` in `website/src/components/FileRenderers.tsx` renders an HTML file as `srcDoc` in an `<iframe sandbox=\"\">` and fetches nothing for it, so a relative `<img>` resolves against the dashboard page and shows as broken. Proposes releasing local pictures into that frame only after the user approves the report: a notice with **Load pictures** (lasts until the report or its pictures change) and a smaller **Always load for this report**, approvals kept in a gateway-owned store the sandbox seals read-only and listed in Settings with Remove. Three phases, each shippable alone; phase 1 stores nothing."
status: draft
author: wangryan7720
created: 2026-12-15
last-audited: 2026-12-16
audited-at: 140c7d8e74
doc-pr:
implementation-prs: []
tracking-issues: [47480]
supersedes: []
superseded-by: []
---

# RFC: Local pictures in the HTML file preview, approved per report

**Status:** draft. Nothing is built. Code citations were checked on main at `140c7d8e74`. Test results are from main at `e02d568839`; the tests of #47519 ran on its head `21640e2d41` merged onto that commit.

## Summary

An HTML file opened in the dashboard file preview shows its relative pictures as broken (#47480). The obvious fix, reading the pictures and putting them into the page, was tried in #47519 and leaks: once local bytes are in a page we do not trust, the page can send them out when the user clicks a link, and no filter I tested closes that.

This RFC proposes that the preview releases local pictures into the frame only after the user approves that report. It offers two approvals: one that lasts until the report or its pictures change, and one that lasts until the user removes it. Approvals live in a gateway-owned store the sandboxed agent cannot write, and are listed in Settings with a remove button.

## Motivation

### Current state

`HtmlViewer` (`website/src/components/FileRenderers.tsx`) loads the file text as a minted `/sandbox-doc/` document (`useSandboxDoc`) in an `<iframe sandbox="">`. The document has its own URL, so a `#section` link stays inside the file, but a relative URL resolves against `/sandbox-doc/`: `../figma/shot0.png` asks the gateway for a path that does not exist, and the picture is broken. Before `34da4e0fa0` the frame was a `srcDoc` one, which resolved relative URLs against the dashboard page; the tests below ran on that frame.

The use case that prompted this: an agent writes `html/report.html` next to a `figma/` folder of screenshots, 10 to 30 MB in total, and regenerates the report several times while the user reads it.

### Why the direct fix leaks

#47519 fetches each relative picture from the parent page through `/api/file-raw` and rewrites the `<img>` to a `data:` URL. The frame keeps `sandbox=""`. The automated GPT 6.1 review on that pull request found the gap, and I reproduced it:

- CSS attribute selectors on the `data:` `src` can show a different link for different byte prefixes. A click on the shown link navigates the frame to an outside host and carries the matched bytes with it. Neither `sandbox=""` nor an in-document CSP stops a frame from navigating itself.
- The in-document CSP is only added once something was inlined (`inlineRelativeImages` in `website/src/components/htmlPreviewAssets.ts`, a file that exists only on #47519, not on main), so a page can learn whether a file exists with no click at all.

A comment on #47519 named the choice: "it is a product call: keep links working and accept the risk, strip them, or only inline when the page has no outside links."

### What I tested

Measured on Dec 15 at `e02d568839` (main) and on `21640e2d41` (the head of #47519) merged onto it. Chromium 145.0.7632.6 and Firefox 146.0.1, driven by Playwright against a throwaway local gateway, with every request to a non-loopback host intercepted, so nothing left the machine. The scripts, fixtures and raw results are linked from the pull request that adds this document. WebKit does not launch on my host and is untested.

**1. Main today.** A report with 8 relative pictures (2 MB each) shows 0 of 8: all 8 are broken.

**2. #47519, what leaks (Chromium).** Each page links to an outside host in one way, and I record what the frame sent out. "Plain" is a left click in the middle of the frame. "Ctrl", "Shift" and "middle" open the link in a new tab.

| Way out | Plain | Ctrl / Shift / middle |
|---|---|---|
| `<a>`, `<area>`, SVG `<a>`, SVG `<set>`, `<a download>` | leaks | leaks |
| link inside a declarative shadow root | leaks | leaks |
| link inside a nested `<iframe srcdoc>` | held | leaks |
| link chosen by CSS from the first bytes of the picture | leaks (`?leak=width321`) | leaks |
| `<form>`, `target=_blank`, `<meta refresh>` | held | not run |

The "link chosen by CSS" row is the reviewer's finding: the page learned a property of a local picture, the picture's width, and sent it to the outside host. In Firefox I ran five of these pages with plain, Ctrl and middle click. Plain click leaks on three (`<a>`, shadow root, bytes). Ctrl and middle click leak on four (all but the SVG `<set>` page, which did not leak in Firefox at all).

**3. #47519, no click needed (Chromium, one run).** The CSP is added only when a picture was inlined. A page with one local picture and one remote beacon: when the local picture exists, the beacon is blocked; when it does not exist, the beacon loads (`/beacon?file=missing`). So the page can tell, with no click, whether a file exists.

**4. Ways to hold it, tried one at a time (Chromium).** The eight pages are the ones in table 2 that leaked.

| Variant | Plain | Ctrl and middle | Shift |
|---|---|---|---|
| CSP held by an outer frame | 0 of 8 leak | 8 of 8 leak | 8 of 8 leak |
| Link targets removed (`<a>`, `<area>`, SVG `<a>`) | 2 of 8 leak: SVG `<set>`, shadow root | 3 of 8 leak: those two, and nested `<iframe srcdoc>` | not run |
| Same, plus SVG animation, form actions and `<meta refresh>` removed | 1 of 8 leaks: shadow root | 2 of 8 leak: shadow root and nested `<iframe srcdoc>` | not run |

Each round closed the hole the last round showed and left another. In Firefox I ran only the outer-frame variant, on five pages, with plain and Ctrl click: 0 of 5 and 4 of 5 leak.

**5. Pictures inside the HTML.** Each picture is a `data:` URL of about 0.94 MB; pages of 3.75, 7.5 and 13.1 MB.

| Page | File preview | Saved as an html artifact |
|---|---|---|
| 3.75 MB, 4 pictures | 0 of 4 | 4 of 4 |
| 7.5 MB, 8 pictures | 0 of 8 | 8 of 8 |
| 13.1 MB, 14 pictures | 0 of 14 | "Couldn't render this artifact" |

The file preview cuts the file at `_FILE_READ_CAP` (512,000 characters, `src/kiro_crew/dashboard/handlers/files.py`), which is kept on purpose (#42982), and says so: "Only part of this file was loaded (it was cut short at the gateway's size limit)". The cap falls before the first picture here.

**6. The existing web app preview** (`src/kiro_crew/dashboard/handlers/webapp_preview.py`), with the same 8 pictures in `public/figma/`. It shows 8 of 8, in an opaque origin, with 0 outside requests. Six attempts to read above the folder (`../`, `%2e%2e/`, `..%2f`, a dotfile) all returned 404. But three sampled 2 MB pictures took 9.2, 14.2 and 7.2 s to arrive (index page: 0.09 s), and the report took 59.9 s on the first open and 59.4 s on the second, so nothing is kept between opens. `_resolve_and_read` scans every file for credentials before serving it. The preview serves only `kind="webapp"` artifacts with a `public/index.html` layout, on Linux and macOS (`_PLATFORM_SUPPORTED`).

**7. Cost of inlining in #47519 (Chromium).** Median of 3 runs. 8 pictures, 16 MB: first frame 2.0 s, all drawn 2.5 s, parent-page JS heap peak 143 MB. 15 pictures, 30 MB: first frame 3.0 s, all drawn 4.4 s, peak 550 MB. After a collection the heap returns to 35 MB.

**8. Click to load, prototyped on a local branch (nothing stored).** The notice shows with 0 of 8 pictures drawn and 0 picture requests; after the click, 8 of 8 are drawn and 8 requests were made. Screenshots of both states are in the description of the pull request that adds this document.

My conclusion from tables 2 to 4: I could not find a filter that makes it safe to hand local bytes to an untrusted page and keep its links. Every block list I tried left a way out.

### The observation this design rests on

The risk depends on who wrote the page, and the preview cannot tell. It only gets a path.

| Who wrote the page | Risk |
|---|---|
| The user, by hand | very low |
| The user's agent, from the user's own data | low |
| The user's agent, after reading web content | some: injected text can steer the agent |
| A download or a cloned repository | high |

The preview has to treat every page as the last row by default. The user knows which row they are in. Today nothing lets them say so.

## Goals

1. A report with relative pictures, up to about 30 MB of them, is readable in the file preview.
2. No local byte reaches the frame unless the user approved that report.
3. Before approval, the page learns nothing about local files, not even whether one exists.
4. An approval is visible, removable, and not writable by a sandboxed agent.
5. A report the agent regenerates many times does not cost a click each time, if the user chose that.

## Non-goals

- Running the report's scripts (#42855) or opening it as a live page (#48261).
- Local stylesheets, fonts or scripts. Only `<img>` with a relative `src`, as in #47519.
- Making an approved page safe against the user clicking a link in it. That risk remains and is stated below.
- Scanning the HTML to judge whether a page is hostile. The test tables show why such a scan cannot be trusted.
- Raising the 512,000-character read cap.

## Design

### 1. Default: release nothing

When the file has relative pictures, the parent page parses the HTML as #47519 does and collects the picture targets. It sends them to the gateway in one **resolve** request.

Resolve is a new owner-gated route. For each target it follows symlinks and returns the real folder, whether the file exists, its size and, from phase 2 on, the SHA-256 of its bytes. It is bounded: at most 200 targets (the `FETCH_MAX_REQUESTS` of #47519) and a time limit per path. A sensitive or unreadable path is answered the same way as a missing one. No picture bytes go to the browser, and nothing from the answer enters the frame. The frame shows the report as it does today, with broken pictures.

A resolve answer is a verdict, not a handle: the file can change before it is read. (`_probe_request_path` in `src/kiro_crew/dashboard/file_api/path_probe.py` says the same of its own answer: "This probe is a verdict, not a handle.") So the read after approval checks again. The read names the folders the user approved, and the gateway refuses a file whose real folder, at the moment it is opened, is not one of them. From phase 2 on, the parent also hashes the bytes it received and releases a picture only if that hash is the one in the fingerprint. The bytes that were hashed are the bytes that are released.

### 2. The notice

Above the frame, in the dashboard's own chrome and not inside the frame, so the page cannot draw over it:

> **This report includes pictures from your computer.**
> 12 pictures from 2 folders. After loading, a link in this report could send them to a website.
> [ Load pictures ]   Always load for this report

- Whether the notice shows, and how tall it is, depends only on the parsed HTML, never on the resolve answer. The summary line counts pictures and folders as the HTML writes them. Otherwise a page could read the frame's size with a CSS media query and learn something about local files with no click.
- The **resolved** folders, not the paths as the page wrote them, open in a popover that does not resize the frame. Folders other than the report's own (the directory that holds the report, and directories below it) are shown with their full path.
- It is a neutral notice, not the red `ErrorNotice`. The existing "could not load" notice stays for real failures.
- **Load pictures** is the main action. **Always load for this report** is a smaller second action and asks once more: "Later versions of this report will load pictures without asking." It is not offered when a resolved folder is a home directory or a filesystem root.
- While pictures load, the notice shows "Loading 3 of 12 pictures" and both actions are disabled. Focus moves the way `useApprovalFocus` in `website/src/components/markdown/remoteMedia.tsx` moves it when its button goes away.

### 3. What each approval covers

| Approval | Covers | Asks again when | Stored |
|---|---|---|---|
| **Load pictures** | This report and these pictures, as they are now | The HTML text changes, or any picture's bytes or resolved path change | The report's real path and a fingerprint |
| **Always load for this report** | This report, whatever it becomes, reading from the folders approved now | A later version points at a picture in a folder that was not approved, or the user removes the approval | The report's real path and the approved folders |

The **fingerprint** is a SHA-256 over the HTML text the frame would render, plus an ordered list of each picture's resolved path, length and SHA-256. It is keyed with the report's real path, so the same HTML copied to another folder is not approved. It covers the pictures and not only the page, because otherwise an unchanged page would load a swapped picture, or a symlink to another picture, with no question.

When a report with a stored fingerprint is opened again, the parent asks resolve for the current hashes and compares. It fetches picture bytes only on a match. On a mismatch no picture bytes reach the browser, and the notice shows.

An approved folder in an "always" approval means that exact directory, not the directories below it.

A document that hit the read cap gets no notice and no pictures, in every phase.

### 4. Where approvals live

A gateway-owned file in a directory the sandbox seals read-only, the way `src/kiro_crew/security/redaction_allow.py` stores allowed link hosts. That module's docstring gives the reason, and it applies here unchanged: "An agent able to edit this list could allow the host it wants to send conversation data to, so the file lives in the `redaction-allow` directory, which the sandbox seals read-only (`sandbox._CREW_READONLY_LEAVES`): only the gateway's own routes write it."

- Three owner-gated routes: list, add one, remove one. They follow `api_redaction_allowed_hosts`, `api_redaction_allow_host` and `api_redaction_revoke_host` in `src/kiro_crew/dashboard/handlers/redaction.py`. There is no whole-list write, so a stale tab cannot erase another tab's approval.
- Each approval belongs to the person who gave it. The owner gate also admits Shared Crew teammates (`is_owner_dashboard_request` in `src/kiro_crew/dashboard/handlers/source_providers.py`: "The machine owner [...], or a Shared Crew teammate on every route but the Terminal"), so list, add, remove and lookup are all keyed by the signed-in person the request is authenticated as. One person's approval never loads pictures for another person.
- Capped like `MAX_HOSTS_PER_WORKSPACE`. Unlike that store, which refuses an add when it is full, a full list drops its oldest fingerprint approval. An "always" approval is never dropped silently: the add is refused and says why.
- Every add and remove is audited. A file that is missing, unreadable or malformed means no approvals, which is the safe direction.
- The list is not reachable by a `setting.change` card.
- Settings shows the list next to the allowed link hosts (`RedactionAllowedHostsCard` in `website/src/pages/settings/SecurityPanelRedaction.tsx`): report name, full path, kind of approval, date, and Remove. A loaded report shows a "Manage" link to it.

### 5. The frame after release

`sandbox=""` stays and scripts stay off. Every released page gets the CSP #47519 uses (`default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'`), unconditionally. Bytes are released only into this frame, never into a frame that runs scripts.

### 6. Refresh and updates

Refresh resolves and reads the pictures again even when the HTML text did not change. When the watched file changes, an in-flight load is cancelled and only the newest version is checked and shown. Old pictures are never left on screen under a new page.

## Migration plan

Each phase is one pull request, ships alone, and can be the last one.

**Phase 1: the gate, per view.** One button, **Load pictures**. Nothing is stored; closing, reopening, Refresh or an update asks again. This is the rule `rfc-redaction-explain-and-reveal.md` §5 already sets for remote images, pointed the other way. It adds the resolve route and the folder check on read, reuses the parser, fetch limits and tests of #47519, and removes its automatic inlining.

Exit criteria:
- With no click, the gateway sends zero picture bytes to the browser for the report, and the frame's document equals the file text.
- Before a click, a page whose local picture exists and a page whose local picture is missing make the same outside requests.
- After a click, a fixture with 8 pictures of 2 MB each shows 8 of 8, and the frame makes no new outside request without a further click.
- Reopening the file shows the notice again.
- A picture whose resolved folder was not listed in the notice is not released.
- A picture swapped for a symlink into another folder, after the notice showed and before the click, is not released.
- Refresh after replacing a picture shows the new picture.

**Phase 2: remember until it changes.** Adds the store, its routes, the Settings list, and the fingerprint. **Load pictures** now lasts until the report or its pictures change. *Blocked on open question 1.*

Exit criteria:
- Reopening an unchanged report shows pictures with no question.
- Each of these brings the notice back, with zero picture bytes sent to the browser: one byte of the HTML changed; one picture's bytes changed; one picture replaced by a symlink to another picture; the same HTML copied to another folder; the approval removed in Settings; the store file made malformed.
- A picture whose bytes change between resolve and read is not released.
- A write to the store from a sandboxed agent shell is refused.
- On a gateway with Shared Crew teammates, an approval one person gave does not load pictures for another person, and does not show in that person's Settings list.
- The commit that adds the store lists its leaf in `_CREW_READONLY_LEAVES` and in `_CREW_CHILD_READABLE_LEAVES` (`src/kiro_crew/sandbox_leaves.py`), the way `redaction-allow` is, and `test/test_sandbox_governance_mask.py` passes.

**Phase 3: always for this report.** Adds the second action. *Blocked on open questions 1 and 2.*

Exit criteria:
- After the HTML is rewritten, pictures from the approved folders load with no question.
- A new version that points at a picture in another folder, or in a directory below an approved one, brings the notice back, naming that folder, and that picture is not released.
- The second action is not offered when a resolved folder is a home directory or a filesystem root.
- Removing the approval in Settings brings the notice back.

**What happens to #47519.** It carries most of phase 1's code. Once this RFC is accepted I would rebase it onto main and rework it in place into phase 1. Until then I would move it to draft, unless a maintainer prefers a fresh pull request.

## Backward compatibility

A report with no relative pictures renders exactly as before. A report with them shows broken pictures today; after phase 1 it shows the same broken pictures plus the notice until the user clicks. No existing file or setting changes meaning. Phase 1 stores nothing, so a revert undoes it fully. Phases 2 and 3 add one store file; a revert leaves it behind, unread.

## Security considerations

**What an approval does not fix.** After release, a page can still leak the pictures it was given if the user clicks a link in it, including with Ctrl, Shift or the middle button. The user accepted that for that report. The notice says so in one line.

**"Always" is the weaker approval.** It covers later versions. If a steered agent rewrites the report, the new page gets pictures from the approved folders with no question. The folder limit bounds where a file is, not what it holds: an agent that can write an approved folder can put any file it can read there under a picture's name. That is why "always" is the smaller action, asks once more, and is limited to the exact folders approved at the time.

**What the agent cannot do.** While its sandbox is on, it cannot write the store, and the routes that add to it are owner-gated (`require_owner_dashboard_request`, as in `src/kiro_crew/dashboard/handlers/redaction.py`). It cannot click the button through the `browser` tool either: that tool refuses the gateway's own port even when it is listed (`browser_local_origins` in `src/kiro_crew/config/sections_dashboard.py`). With the sandbox off, the agent can write anything the user can, here as everywhere else.

**Reach.** `api_file_raw` (`src/kiro_crew/dashboard/file_api/editor.py`) binds "the dashboard-user class, whose reach is the whole host", and the path it serves is canonicalized with `realpath` (`_validate_dashboard_path` in `src/kiro_crew/dashboard/file_api/path_probe.py`), so a `..` or a symlink in a report can name a picture anywhere. This design does not narrow that route for other callers. It narrows what is **released** into the preview: only pictures whose real folder, checked again when the file is opened, is one the user saw.

**Habit clicks.** A notice people click through protects little. Two things work against that here: nothing is asked for reports without local pictures, and an approved report stops asking.

**Relation to §5 of the redaction RFC.** That section says "Approval is deliberately per-impression" and gives the reason: "a persisted approval is an allow-list, and an allow-list for agent-written URLs is Settings-grade security state that must be dashboard-written, human-revocable and auditable — exactly the machinery rollout step 3 builds for blocked links. Until that exists, re-clicking is the honest cost; a durable per-host allow rule is step 3's job, not a side effect of viewing an image." Phase 1 follows it exactly. Phases 2 and 3 persist approvals, so they take on what that passage asks for: the store is written only by the dashboard's owner-gated routes, every entry is listed and removable in Settings, and every add and remove is audited. An approval is never a side effect of viewing. Both are explicit actions, and "always" asks once more.

**Scripts.** If #42855 ships its per-file "Run scripts" control, the two approvals must not combine: a frame that runs scripts could send released bytes out with no click. That needs its own decision.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Phase 1 alone, forever | The smallest change, and the fallback if stored approvals are declined. It asks on every open and every update of the same report, which is the main cost for a report that is regenerated often. |
| A user-held list of trusted folders (the shape of VS Code Workspace Trust) | No click per report. But trust sits on a place, so every page the agent ever writes there is covered. |
| A code scan that warns about outside links | The test tables show such scans miss hiding places, so the warning could not be trusted. |
| Removing all links once pictures are released | Same gaps, and it breaks links in honest pages. |
| Serving the report's folder through the web app preview | Already isolated, but the per-file credential scan made a 16 MB report take about 60 s in two runs. Making that scan cheaper is a change to a security control and a different RFC. |
| Embedding pictures in the HTML | Stopped by the read cap on purpose (#42982). |

Other tools take the per-document route. Jupyter ([security docs](https://jupyter-server.readthedocs.io/en/latest/operators/security.html)): "The central question of trust is “Did the current user do this?”", with a fingerprint per document: "a signature is computed from a digest of the notebook’s contents plus a secret key. This is stored in a database, writable only by the current user."

## Open questions

1. **Store.** Extend `redaction_allow` with a second list, or add a sibling store with the same sealing? I lean to a sibling: the two lists answer different questions.
2. **A hard outer limit for "always".** Should approved folders also have to sit inside the report's workspace, so "always" can never reach, say, the user's home pictures?
3. **Memory.** A page with 30 MB of pictures (15 pictures) peaked at 550 MB of parent-page heap in #47519, measured 3 times, because `data:` URLs hold each picture more than once. `blob:` URLs do not load in a sandboxed `srcDoc` frame. Is that peak acceptable, or should the per-document budget (`DOCUMENT_BUDGET_BYTES` in #47519's `htmlPreviewAssets.ts`, 32 MiB) be lower than my own use case needs?
4. **An outer-frame CSP.** Holding the CSP in an outer frame blocked plain-click navigation in my tests. It does not block Ctrl, Shift or middle click. Worth one more frame?
5. **Scope of an approval.** Approvals are per person (Design 4). Should they also be per workspace, as allowed link hosts are, so that the same person approves again in another workspace?
