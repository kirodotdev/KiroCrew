# Closing a chat that a scheduled job reports to asks first and names the job

Summary: Closing a dashboard chat that owns an enabled scheduled job whose results land in that chat asks first, even with "Confirm Before Closing Session" off, and names the jobs; a history-row delete says they are released to the Schedule page; the folder and stale-session cleanup panels note them; only a script job's results land in that chat, so only script jobs ask (an agent job's results go to its own tab and the bell), and a close never waits on the network.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-02

## Decision
Closing a dashboard chat that owns an enabled scheduled job whose results land in that chat asks first, even with "Confirm Before Closing Session" off, names the jobs and says their results arrive as notifications while it is closed; a history-row delete names them and says they are released to the Schedule page; the folder and stale-session cleanup panels show a note on that row; only a script job's results land in that chat, so only script jobs ask (an agent job's results go to its own tab and the bell), and a close never waits on the network.

## Why
After a close a job's results stop showing in the chat, and a delete releases the job, and nothing told the person. It asks only for jobs whose results land in that chat, and reads the job list the dashboard already has, so a close does not wait.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/45688#issuecomment-7340433759
- https://github.com/kirodotdev/KiroCrew/issues/45688
