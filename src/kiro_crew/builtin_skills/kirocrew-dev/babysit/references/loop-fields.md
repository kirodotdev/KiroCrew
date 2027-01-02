# Banner and loop updates

Moved verbatim from the babysit skill's "Same-session timer" section.

- A short `banner` keeps a long instruction out of stored transcript rows while
  the model receives it whole. Dashboard only; channel loops refuse it with 400.
  `monitor_update(banner="")` clears it.
- `monitor_update(message?, interval_secs?, max_cycles?, max_runtime_secs?, banner?)`
  preserves the count and omitted fields. Do not mix these with structured-only
  `target`, `objective`, `max_agent_turns`, `max_tokens`, `max_provider_errors`
  or `wake_instructions`. On Webex, stop and create a new finite loop instead.
