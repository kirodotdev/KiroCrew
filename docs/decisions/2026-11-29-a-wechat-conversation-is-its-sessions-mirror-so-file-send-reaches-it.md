# A WeChat conversation is its session's mirror, so `file_send` reaches it

Summary: A Weixin conversation binds itself as its session's origin and mirror, as six other channels' conversations do, so `file_send` delivers into the WeChat chat (an image up to 10 MB as a picture, any other file as a file) and a dashboard turn on that session is sent there too; Pause replies stops it.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

A Weixin (personal WeChat) conversation binds itself as its session's origin
and mirror on every turn, as Feishu, WeCom, Telegram, Discord, Teams and Webex
conversations do, so `file_send` delivers into that chat (an image up to 10 MB
as a picture, any other file as a WeChat file) and a turn taken on that session
from the dashboard is also sent there; the session's Pause replies row in the
dashboard stops that.

## Why

- The issue asks for `file_send` to reach people who are on WeChat rather than
  at the dashboard, and the file leg delivers only to a session's mirror.
- The dashboard already shows a WeChat-born session as linked to WeChat; the
  binding makes that link deliver.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/21041 -- the request, item 1.
- https://github.com/kirodotdev/KiroCrew/issues/21041#issuecomment-7262252024 --
  the maintainer decision on the issue.
