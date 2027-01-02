# In Ask Kiro Crew, an ordinary control named exactly is used at once, with no model and no card

Summary: In Ask Kiro Crew, a request that says the exact name of one switch, tab or ordinary button in the app in front, and what to do with it, is done at once on the quick path: no decision model judges it and no approval card shows, in a chat on Approve for me, Trust or YOLO and in every mode where "Do short desktop tasks without asking at each step" is on; what sends, deletes, pays or the like, what shows something to everyone and a switch that protects, such as a firewall, are excepted and handled as before (supersedes one entry in part).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2027-01-01
Supersedes: 2026-12-30-the-quick-path-judges-the-control-it-would-press-not-the-words-of-the-request.md (in part: only that "nor one that the decision model does not clearly call undoable" does not hold for a control that is named this way)

## Decision

In Ask Kiro Crew, a request that says the exact name of one switch, tab or ordinary button in the app in front, and what to do with it, is done at once: no decision model judges it and no card shows. It starts no agent, so Kiro Agent's own safety check does not judge it either.

**Where.** This holds in a chat on Approve for me, Trust or YOLO, also when no decision model is set up. It holds in every mode where the person switched on "Do short desktop tasks without asking at each step": that switch is the person's consent. On Normal and Reads without that switch, such a request goes to the agent and its cards.

**What is exact.** The request holds the whole name of one control, one verb, and besides them only small words of a closed list, such as "please". A button whose name already says what to do, such as "Pause", needs no verb. A request with any other word, a name that two controls have, and a question are not exact: they are handled as before, by the decision model where one is asked, else by the agent and its cards.

**What is always excepted** from this entry, and handled as before: by the decision model where one is asked, else by the agent and its cards.

- A control that sends, deletes, pays or does the like. The quick path never presses one, whatever a decision model says, so it is always the agent's.
- What shows something to everyone, such as turning on a switch called "Public".
- Turning a switch that protects, such as a firewall, off or on.
- Every such request on a machine where `hooks.confirm_tools`, `hooks.auto_deny_tools` or an organization's policy covers `computer_click` or `computer_get_state`.

This is the least: the build may except more, never less.

All else in the entry above holds as it is:

- A request may take the quick path whatever words it holds. What counts is the control that would be pressed.
- The quick path presses no control whose name says that it sends, deletes, buys, signs in or only answers a question.
- It presses no control that the decision model does not clearly call undoable, unless the control is named exactly as above.
- It never works in a terminal or in the apps on its closed list, such as System Settings, Passwords and the App Store.

This holds from the pull request that builds it; until then the current behaviour stands.

## Why

- The owner's answer, 2027-01-01: "都同意" (I agree to all of them), to a list with this point: "名字说得完全一致的开关、标签页和普通按钮直接做，不问模型也不弹卡片；发送、删除、付款等除外。" (A switch, a tab or an ordinary button whose name the person says exactly is used at once, with no question to a model and no card. Sending, deleting, paying and the like are excepted.)
- Told with it the same day: this works without a decision model too, and what shows something to everyone or takes a protection away, such as a firewall, is always excepted as well.
- The owner was asked about the point as it is quoted here. The modes, what counts as exact and the machines with a rule of their own come from the design, and each of them only narrows it.
- Measured the same day, and not told with it: of 2,220 kept test sentences, 91 are of this kind, exact and not excepted. All 91 were read right, and no control was picked that a sentence did not mean. A decision model said no to 16 of the 91, and was wrong each time.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/63180#issuecomment-8297318838 -- point 1, the owner's answer and what was told with it. An agent posted this record from the owner's account and says so in it; the owner did not write the comment.
