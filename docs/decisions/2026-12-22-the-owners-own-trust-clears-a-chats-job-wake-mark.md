# The owner's own Trust clears a chat's job-wake mark

Summary: The owner's own Trust or YOLO pick on a chat, a "Trust this worker" press on the Crew card of the worker's clean verified creator, and a kept chat restored from a record with no `wake_clean` key clear the chat's job-wake mark; a third-chat write after the pick began marks it again, and Bot wakes and deny-rule cards are unchanged. Supersedes the 2026-12-20 wake entry in part.
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-22
Supersedes: 2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md (in part: a kept chat restored from a record with no `wake_clean` key, and a mark nothing could clear)

## Decision

A chat's job-wake mark (`_wake_foreign_wrote`, read by `background_tasks.wake_follows_chat_mode`) is cleared, so its job wakes take its Trust again, when the owner picks Trust or YOLO for a chat they drive (its picker, or a card in its own pane), when the owner presses "Trust this worker" on the Crew card of the worker's verified, clean creator (`background_tasks.creator_vouches`), and when a kept chat is restored from a signed kept-grant entry with no `wake_clean` key at all, which a release that did not record the mark wrote; a write from a third chat after the pick began, or any later one, marks the chat again, an All chats press and a Normal pick clear nothing, a Bot's wake rules and the deny-rule mark (`_others_wrote`) are unchanged, and the rest of the 2026-12-20 entry stands.

## Why

- Nothing could clear the mark. A chat stayed marked until a user stop, and the kept-grant record carried the mark across every graceful restart. A marked conductor cannot vouch for its workers, so every worker it dispatched was marked too, and each of their job wakes raised a card that expired unanswered.
- The first boot of the release that started keeping the mark read every kept chat as marked, because the older record had no `wake_clean` field. That is how the owner's conductors were marked, with no foreign write at all.
- Pressing Trust on a worker's card set `_trust`, which the worker already held, and left the mark as it was. So the press did nothing for the next wake.
- The owner ruled that background jobs matter, that a conductor's and a worker's Trust must be respected, and that a card is not always needed. A Trust the owner picks or presses is that person vouching for the chat now.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56243#issuecomment-7895204754 -- the owner's ruling this extends.
- `docs/decisions/2026-12-20-a-workers-job-wake-keeps-trust-when-only-its-creator-wrote.md` -- the entry this supersedes in part.
- `docs/request-for-change/rfc-crew-background-jobs.md` -- the wake rule.
