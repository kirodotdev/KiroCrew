# A dashboard Stop hook gets the whole turn

Summary: In a dashboard chat, a `Stop` hook's stdin carries `turn_transcript`, the turn's text and its own finished tool calls in order, each call as its Hooks-page `PostToolUse` hook gets it, bounded as it is kept (output, title and input strings cut to 2,000 characters, at most 100 calls and a count of the rest), every value redacted through the loaded credential policy whatever the redaction setting; a turn a linked channel thread started, and channel and sub-agent Stops, do not get it.
Decided by: Bolin Chen (bolichen97), Kiro Crew maintainer
Date: 2026-12-20

## Decision

In a dashboard chat, a `Stop` hook's stdin carries `turn_transcript`: the turn's text and its own finished tool calls in order, each call where it finished. A `text` entry holds the text the agent showed before, between or after its calls; a call a native sub-agent of the turn made is not listed. A `tool` entry holds the call's `tool_name`, `tool_input` and `tool_response` as its Hooks-page `PostToolUse` hook gets them, with the output cut to its first 2,000 characters. Each entry is bounded when the turn keeps it: the title and each input string are cut to 2,000 characters, the whole input to 8,000 together (each value or container counting at least one, and a field whose key would be cut or match a key already kept left out, counting one), and the entry says so. The list keeps the first 100 calls and then counts the rest in an `omitted` entry. Every value is redacted through the loaded credential policy whatever the redaction setting, and `assistant_text` is unchanged. Every hook the fire runs gets the same list. A turn a linked channel thread started, a channel turn and a sub-agent's `Stop` do not get it, and the hooks reference says so.

## Why

- A Stop hook that checks the whole turn (the notes between tool calls, or a reply's claims against the tool results) saw only the final segment.
- A `transcript_path` to the session file was not chosen. That file is Kiro Crew's own row format, so it would become part of the hook contract, and a hook written for Claude Code could not parse it anyway. It also follows the owner's redaction setting, while a Stop hook's input is always redacted.
- The list is built from the live turn, so an Incognito or Temporary chat needs no special case: its hooks already get `assistant_text` and each call's output.
- The key is additive: a hook that reads only `assistant_text` keeps working.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/56107#issuecomment-7895163563 -- the decision, as a maintainer listed in `MAINTAINERS.md`.
- https://github.com/kirodotdev/KiroCrew/issues/56107 -- the request.
