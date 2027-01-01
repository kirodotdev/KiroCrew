# In a voice conversation with Ask Kiro Crew, the first sentence and the next one after a reply need no name

Summary: When no decision model answers, the first sentence after the person starts a voice conversation with Ask Kiro Crew counts as meant for it without its name, and so does the next sentence that begins within 8 seconds after it finished a reply (supersedes, in part, the 2026-12-16 entry on speech meant for it).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-28
Supersedes: 2026-12-16-ask-kiro-crew-voice-is-full-duplex-and-answers-only-speech-meant-for-it.md (in part: "staying silent and still" for people talking to each other, only for the first sentence after the person starts and the next one after each reply, and only while no decision model answers)

## Decision

When no decision model answers, the first sentence after the person starts a voice conversation with Ask Kiro Crew counts as meant for it without its name, and so does the next sentence that begins within 8 seconds after it finished a reply, whatever the reply ended with.

Two limits come from the pull request that builds it, not from the maintainer: the first sentence has to begin within 8 seconds after listening starts, and a decision model that answers decides instead.

## Why

- Speech recognizers often write "Kiro" as another word, so a request said with the name was not sent.
- The person's own press to start is a stronger sign than the name.
- Known and accepted: words said to somebody else in that time may go to the agent.
- The maintainer agreed to this proposal with "同意" ("agreed").
- The rest of the 2026-12-16 entry stands: full duplex, talking over it, and staying still for other people's talk at every other time.

## Evidence

- [#62034 (comment)](https://github.com/kirodotdev/KiroCrew/pull/62034#issuecomment-8180710136) -- the decision, on the pull request that adds this entry.
- [#62033](https://github.com/kirodotdev/KiroCrew/pull/62033) -- the pull request that builds it.
- `docs/decisions/2026-12-16-ask-kiro-crew-voice-is-full-duplex-and-answers-only-speech-meant-for-it.md` -- the decision it changes in part.
