# In a voice session the person opened, everything said is for the agent, and no mechanism judges whom it was said to

Summary: In a voice session with Ask Kiro Crew that the person opened, what is said counts as said to the agent: no rule and no decision model judges whom a sentence is for, and none holds words back; only the agent's own voice is kept out. Supersedes the 2026-12-16 entry on its voice in part and the 2026-12-28 entry on the two sentences without a name.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-30
Supersedes: 2026-12-16-ask-kiro-crew-voice-is-full-duplex-and-answers-only-speech-meant-for-it.md (in part: that it tells speech meant for it from people talking to each other and stays silent and still for the latter); 2026-12-28-in-a-voice-conversation-the-first-sentence-and-the-next-one-after-a-reply-need-no-name.md (as a whole: no sentence needs a name)

## Decision

In a voice session with Ask Kiro Crew that the person opened, what is said counts as said to the agent: no rule and no decision model judges whom a sentence is for, and none holds words back. Only the agent's own voice is kept out.

Where the live voice answers by itself, the model that talks may choose to say nothing. That is its answer, never a rule that holds the words back.

## Why

- The owner's words, after hearing that a decision model judged each sentence and that by its bars 15 of 25 sentences of one conversation were held: "直接去掉这个机制" (just remove this mechanism).
- Known and accepted: words said to somebody else while the session is open go to the agent too.
- The rest of the 2026-12-16 entry stands: the whole computer, full duplex, talking over it, a fast response.

## Evidence

- [#62906 (comment)](https://github.com/kirodotdev/KiroCrew/pull/62906#issuecomment-8223122094) -- the decision, first given in [#62828 (comment)](https://github.com/kirodotdev/KiroCrew/pull/62828#issuecomment-8218256662).
- [#62828](https://github.com/kirodotdev/KiroCrew/pull/62828) -- the pull request that builds it for the panel.
- `docs/decisions/2026-12-16-ask-kiro-crew-voice-is-full-duplex-and-answers-only-speech-meant-for-it.md` and `docs/decisions/2026-12-28-in-a-voice-conversation-the-first-sentence-and-the-next-one-after-a-reply-need-no-name.md` -- the decisions it changes.
