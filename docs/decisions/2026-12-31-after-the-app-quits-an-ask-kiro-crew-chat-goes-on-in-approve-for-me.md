# After the app quits, an Ask Kiro Crew chat goes on in Approve for me, given or picked by hand

Summary: When the person quits the desktop app and opens it again, a chat of the Ask Kiro Crew panel that was in Approve for me goes on in it, given by the panel or picked in that chat; Reads, Trust, every other chat, `kirocrew stop` and Ctrl+C keep the rule of 2026-11-18 and 2026-12-15 (supersedes both, in part).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-31
Supersedes: 2026-12-15-every-permission-state-survives-a-restart-and-an-old-yolo-becomes-trust-on-all-chats.md (in part: "only a stop the user chose clears what it cleared before", for this one kind of chat and the desktop app's Quit alone); 2026-11-18-yolo-and-chat-trust-survive-every-exit-the-user-did-not-choose.md (in part: that after the desktop Quit "the next boot restores nothing", for the same chat alone)

## Decision

When the person quits the desktop app and opens it again, a chat of the Ask Kiro Crew panel that was in Approve for me goes on in it, whether the panel gave it that mode or the person picked it in that chat.

- A panel chat in which the person picked Normal stays in Normal.
- What ends Approve for me in a chat after an update ends it here too: the `approval_modes` policy, a governance profile, an engine without that mode.
- Reads and Trust in such a chat, a mode set with All chats, and every other chat follow the two decisions above unchanged. So do `kirocrew stop` and Ctrl+C on a foreground gateway, which end the mode of every chat.
- Where Kiro Crew cannot tell that the app's Quit, and no other stop, ended the chat, or that the panel made it, the mode ends as before.

## Why

- The owner's answer, 2026-12-31: "都同意" (I agree to all of them), to a list with this point: "您手动选了 Approve for me 的面板聊天，退出重开后继续用这个模式。" (A panel chat in which you picked Approve for me by hand goes on in that mode after you quit the app and open it again.)
- Told with it: a chat whose mode nobody set by hand goes on in Approve for me too, which the owner had agreed to on 2026-12-30, and one in which the person picked Normal stays in Normal.
- The last two points of the decision are the limits of that answer: the owner was asked about Approve for me in a panel chat and the app's Quit, and about nothing else.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63076#issuecomment-8264469439 -- the point and the owner's answer. An agent posted this record from the owner's account and says so in it; the owner did not write the comment.
- https://github.com/kirodotdev/KiroCrew/pull/63076 -- the setting for the mode a new panel chat starts on, which this follows.
