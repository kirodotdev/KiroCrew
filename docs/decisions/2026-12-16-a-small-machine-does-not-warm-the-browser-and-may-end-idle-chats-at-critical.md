# A small machine does not warm the headless browser at gateway start and may end idle chats at critical

Summary: On a machine with 16 GiB of RAM or less, the headless browser is not warmed at gateway start and starts at the first `browser` call, and an idle chat (as the RFC in #50821 §3.4 defines it) may have its runtime ended at `critical`; larger machines keep the warm start from #26950 and gain only the 30-minute idle stop.
Decided by: buluoray (maintainer), owner of the small-machine work
Date: 2026-12-16

## Decision

On a machine with 16 GiB of RAM or less (the small-machine rule of the RFC in #50821), the headless browser is not warmed at gateway start and starts at the first `browser` call, and an idle chat, as that RFC's §3.4 defines it, may have its runtime ended when memory reaches `critical`; larger machines keep the warm start from #26950 and gain only the 30-minute idle stop.

## Why

- At a fresh start on Linux the warm browser is the largest single holder, 457 of 941 MiB and 15 of 29 processes, whether or not any chat ever browses. Skipping it costs one wait on the first `browser` call.
- An idle chat holds about 385 MiB that nobody uses, and nothing else gives that memory back before the 3600 s timer.
- This settles the design question only. The merge still waits on the numbers in §3.2 (shared MCP servers measured +174 MiB at 1 runtime, -116 MiB at 3), so §3.2 stays measured, not proposed as a default yet.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/50821#issuecomment-7753997491 -- the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/pull/50821 -- the RFC, §3.4 and §3.5, with the measurements.
- https://github.com/kirodotdev/KiroCrew/pull/26950 -- the warm start this reverses on small machines only.
