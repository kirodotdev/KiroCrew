# A cron job can set the caption its result posts start with

Summary: `kirocrew cron add` and `cron update` take `--header "<text>"`, posted as typed in place of `⏰ *Cron: <name>*` at the start of a job's result posts in Slack and in the chat channel it posts to, and `--no-header` for none; `cron update --header=` goes back to the default; the dashboard notification title, failure and interrupt messages and reminders keep their own titles.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

`kirocrew cron add` and `cron update` take `--header "<text>"`, posted as typed in
place of `⏰ *Cron: <name>*` at the start of the job's result posts in Slack and in
the chat channel it posts to, and `--no-header` for no caption; `cron update
--header=` goes back to the default caption, and an empty `--header` on `cron add`
keeps the default. The dashboard notification title, the failure and interrupt
messages and reminders keep their own titles, and `kirocrew cron list` shows a
caption that is set.

## Why

- Several reports posted to one conversation all started with the same caption,
  so they could not be told apart from the first line, which is often all a
  notification shows.
- `--header=` going back to the default is what every other `cron update` option
  does with an empty value, so "no caption" gets its own `--no-header`.
- The dashboard notification title is web-UI text, which stays without emoji, and
  a title cannot be empty, so it keeps `Cron: <name>`.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/43157#issuecomment-7257090873 -- the
  maintainer's decision on the issue.
- https://github.com/kirodotdev/KiroCrew/issues/43157 -- the request.
