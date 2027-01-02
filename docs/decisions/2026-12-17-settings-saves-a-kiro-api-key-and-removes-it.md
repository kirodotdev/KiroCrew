# Settings saves a Kiro API key, lets it come first, and removes it

Summary: With Kiro Agent as the harness, the owner's Settings > Kiro account saves `KIRO_API_KEY` to `.env`, turns on `agent.kas_api_key_sign_in`, and with **Use this key instead of my sign-in** (`agent.kas_api_key_first`) puts the key before a stored sign-in; no part of the key is shown, a saved key gets Replace key and Remove key, and a launch key gets Stop using key. Supersedes the Settings half of the 2026-11-29 no-sign-out entry.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-17
Supersedes: 2026-11-29-a-kiro-api-key-sign-in-has-no-sign-out-and-shows-no-balance.md (the Settings half only: the card's line to set `agent.kas_api_key_sign_in` to false and restart)

## Decision

With Kiro Agent as the harness, the machine owner's Settings > Kiro account offers **Use a Kiro API key**, which writes `KIRO_API_KEY` to the data home's `.env` and turns on `agent.kas_api_key_sign_in`. When a Kiro Crew sign-in is stored, **Use this key instead of my sign-in** (`agent.kas_api_key_first`, ticked by default) puts the key before it, and the sign-in is kept. No part of the key is ever shown. A key saved here gets **Replace key** and **Remove key**; Remove takes it out of `.env` and turns both settings off. A key set in the launch environment gets only **Stop using key**, which turns the settings off and leaves the environment as it is.

## Why

- The maintainer's words in the dashboard on 2026-12-17: "我觉得API key的配置有点麻烦 UI上也应该有所显示如何配置API key? 这样用户可以放入API KEY并且指向API KEY为主要登录渠道" (setting up the key takes three manual steps, and a stored sign-in always wins over it).
- He approved the three-panel design (the choice, the form, the key in use) the same day.
- Unchanged from the 2026-11-29 entry: Sign out does not apply to the key, `kirocrew kas logout` keeps its line to turn the setting off, and the balance rules stand.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55013#issuecomment-7825468284 -- the maintainer decision.
- https://github.com/kirodotdev/KiroCrew/issues/55013 -- the issue.
