# Pods sign in with a Kiro API key the owner saves once

Summary: The machine owner saves one Kiro API key for pods and can choose `pods.sign_in` `api_key`, so every new pod signs in with it with no per-pod setup and no `kiro-cli` sign-in; `host` (the default) keeps what pods did before, only the owner's own dashboard request sets, replaces or removes the key, and an app or agent tool changes the mode only.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-20

## Decision

The machine owner can save one Kiro API key for pods and choose the pod sign-in mode `api_key` (`pods.sign_in`); every pod `kirocrew pod up` starts after that is signed in with the key, with no per-pod setup and no `kiro-cli login`, while the default mode `host` keeps what pods did before, only the owner's own dashboard request sets, replaces or removes the key, and an app or agent tool may change only the mode.

## Why

- The maintainer's words on 2026-12-20: "需要让它支持kiro的API key登录。用户可以选择直接在UI里输入API key，这样我们启动新的Pod之类的话，就不需要再配置API key，或者让用户手动去做kiro-cli登录" (pods must support Kiro API key sign-in; the owner types the key once in the UI, so a new pod needs no key setup and no manual `kiro-cli` sign-in).
- Kiro Crew is removing kiro-cli, so a pod can no longer rely on a kiro-cli sign-in copied in from the host.
- The key never passes through a chat: a tool can choose the mode, and no route returns the key.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/57090#issuecomment-7947985236 -- the maintainer's decision, restated for the record on the pull request
  that adds this entry. An AI agent posted it from the maintainer's account on the
  maintainer's instruction; the maintainer did not type it. It decides that pods sign in with a Kiro API key the owner saves for pods, which no chat, app backend or agent tool argument carries and the gateway never exports, and an agent tool may switch the mode but never set or read the key.
- https://github.com/kirodotdev/KiroCrew/issues/57061 -- the issue it answers.
