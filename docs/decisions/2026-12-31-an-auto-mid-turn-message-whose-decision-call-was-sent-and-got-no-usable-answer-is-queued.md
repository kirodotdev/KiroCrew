# An Auto mid-turn message whose decision call was sent and got no usable answer is queued, not steered

Summary: A message sent with Auto during a running turn is queued when its decision call was sent and got no usable answer, and still steers when the call stopped before anything was sent.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-31

## Decision

A message sent with **Auto (decision model)** during a running turn is queued for the next turn when its decision call was sent and got no usable answer (a timeout, a provider error, or an answer that is not steer or queue), and still steers when the call stopped before it was sent, such as with a missing or unsupported API key.

## Why

- The maintainer's words: "queueing a mid-turn message when the decision call gets no usable answer is accepted."
- The same comment asked that "a failure raised before any request is sent (missing or unsupported API key) should steer, not queue".

## Evidence

- [#59321 (comment)](https://github.com/kirodotdev/KiroCrew/pull/59321#issuecomment-8241005961): the decision.
- [#59321](https://github.com/kirodotdev/KiroCrew/pull/59321): the pull request that builds it.
- [#58190](https://github.com/kirodotdev/KiroCrew/issues/58190): the issue with the timings and the alternatives.
