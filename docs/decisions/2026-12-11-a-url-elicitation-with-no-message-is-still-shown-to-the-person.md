# A URL elicitation with no message is still shown to the person

Summary: An MCP URL elicitation whose `message` is absent, `null` or blank is drawn as the usual link card with no message text instead of being declined without a card; a form still needs a message, a non-string `message` is still refused, and every check on the link is unchanged.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-11

## Decision

An MCP URL elicitation whose `message` is absent, `null` or blank is drawn as the usual link card, with no message text, instead of being declined without a card. A form elicitation still needs a message, a `message` that is not a string is still refused, and every check on the link stays as it is.

## Why

- The issue's root need: "when a remote MCP server needs a person to visit a URL to continue, the person must see that URL and be able to open it from the chat."
- A URL request that carries a message already showed the card and was retried after "I've finished". The one shape found that gave the reported symptom was a URL request with no `message`, which Kiro Crew declined without a card.
- The card names the server, the link's host and the link without the message, so nothing the person needs to decide is missing.
- MCP makes `message` required, but a server or a gateway in front of one can leave it out.
- Not chosen here: putting the link into the tool error text for the agent.

## Evidence

- Maintainer decision: https://github.com/kirodotdev/KiroCrew/issues/51226#issuecomment-7632776086
- Issue: https://github.com/kirodotdev/KiroCrew/issues/51226
