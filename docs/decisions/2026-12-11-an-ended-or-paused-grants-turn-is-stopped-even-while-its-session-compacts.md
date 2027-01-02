# An ended or paused grant's turn is stopped even while its session compacts

Summary: When a local grant ends or is paused while its turn's session is compacting, that turn is force-stopped at once and a turn the stop cuts short reads `cancelled`; the stop stays cooperative otherwise, and the owner's own first Stop during a compaction is still declined.
Decided by: Bolin (maintainer, @bolichen97)
Date: 2026-12-11

## Decision

When a local grant ends (revoked, given up, or a code or refresh token comes back) or is paused while one of its turns runs on a session that is compacting, that turn is stopped at once, as a forced stop, and a turn the stop cuts short reads `cancelled`. Only that stop is forced, and only while the session compacts; it is the cooperative stop otherwise. The owner's own first Stop during a compaction is still declined, and the app's own `POST /v1/responses/{response_id}/cancel` is unchanged. The last clause of the 2026-12-03 amendment (6) on `POST /v1/responses`, "a stop is not forced on a session that is compacting", is dropped.

## Why

- A grant that has ended or is paused runs no turn. A cooperative stop is declined while the session compacts and nothing makes it again, so only a forced stop ends that turn.
- The forced stop restarts only that request's own session. As after the owner's own forced Stop during a compaction, its agent then keeps only a recent excerpt of the conversation, which matters only if the owner reopens that session from History. The grant's stop already restarts the session today when a turn does not answer it.
- The maintainer accepted the dropped clause on #48509 as a trade-off tracked in #48608. This decision closes that trade-off.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/48608#issuecomment-7610709949 -- the maintainer's decision, posted from the maintainer's account by their agent on their order.
- https://github.com/kirodotdev/KiroCrew/issues/48608#issuecomment-7614073901 -- the correction to that decision's reason, posted the same way: the restarted session keeps only a recent excerpt.
- https://github.com/kirodotdev/KiroCrew/pull/48509#issuecomment-7502684931 -- the sign-off that accepted the amendment and named this trade-off.
- https://github.com/kirodotdev/KiroCrew/issues/48608 -- the issue.
