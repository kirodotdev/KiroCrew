# A `.msg` file uploads whether it is an Outlook message or a plain-text file

Summary: The chat composer and the Files panel accept a `.msg` file whether it is an Outlook message or plain text, and the agent gets the uploaded file, not extracted text.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-19

## Decision

The chat composer and the Files panel accept a `.msg` file whether its bytes are
an Outlook message or plain text, and the agent gets the uploaded file to read,
as it does an uploaded `.pdf`; the message is not turned into text at upload.

## Why

- People who work in Outlook drop saved messages into the chat for the agent to
  read; the upload refused them while the Knowledge Library accepted them.
- Plain-text `.msg` files, such as ROS message definitions, use the same
  extension as Outlook messages, so a check for the Outlook format would refuse
  them here and in the Knowledge Library, which reads them as text.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/39098#issuecomment-7014723666 --
  the maintainer decision on the issue that asked for it.
- https://github.com/kirodotdev/KiroCrew/issues/39098 -- the request.
