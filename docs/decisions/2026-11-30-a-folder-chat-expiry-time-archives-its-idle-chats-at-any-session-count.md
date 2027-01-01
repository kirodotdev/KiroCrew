# A folder's Chat expiry time archives its idle chats at any session count

Summary: A folder's "Chat expiry time (hours)", in the New folder and Folder settings dialog after "Default first prompt", moves a chat filed there (or in a subfolder with no value of its own) that has been idle that long to Older Sessions at the next hourly check, whatever the open-session count, with every existing keep rule, replacing the global idle days for that folder and posting no notice; empty follows the global setting and 0 is not accepted.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30

## Decision

A folder has a "Chat expiry time (hours)" field in the New folder and Folder settings dialog, right after "Default first prompt"; a chat in that folder, or in a subfolder with no value of its own, that has been idle that many hours moves to Older Sessions at the next hourly check whatever the open-session count, keeping every rule that keeps a chat today, replacing the global idle days for that folder's chats, and posting no bell notice; empty means the folder follows the global setting, and 0 is not accepted.

## Why

- The request was a per-folder override of the idle expiry for folders of short-lived chats (cron runs, ticket triage), applying whether or not the 450-open-sessions mark is reached.
- Whole hours cover the request's "12 hours or 1 day" with one plain number field, like the global setting.
- 0 is refused rather than read as "never", so nobody types it in a subfolder to opt out and silently keeps the parent's expiry.
- No notice: the person set the expiry on that folder, as they would close the tab, and a folder that clears every day would otherwise post a notice almost every hour.

## Evidence

- The ruling: https://github.com/kirodotdev/KiroCrew/issues/44924#issuecomment-7279343024
- The request: https://github.com/kirodotdev/KiroCrew/issues/44924
