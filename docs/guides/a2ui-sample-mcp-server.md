# A2UI sample MCP server

<!-- docs-lint: defines feedback_form_messages, status_card_messages -->

A small MCP server that shows [A2UI](https://a2ui.org) 1.0 surfaces in a Kiro Crew
chat, through the MCP Apps path Kiro Crew already has. It needs no core change and no
install step. Use it to see how an A2UI payload, a button action and an app-only
tool behave on this host, or as the starting point for your own server.

A2UI describes a screen as JSON: components from a catalog (here the A2UI basic
catalog) that the renderer draws with its own widgets. The server sends data, never
HTML or script, so the agent cannot put its own code on the page.

The server is [`assets/a2ui-sample-mcp-server.py`](assets/a2ui-sample-mcp-server.py).
It is Python standard library only and speaks MCP over stdio.

## Tools

| Tool | Who can call it | What it does |
|---|---|---|
| `a2ui_feedback_form` | the agent | Shows a form: name, a rating, comments, a checkbox and a **Submit** button. |
| `a2ui_submit_feedback` | the form only | The **Submit** button calls it with the form values. The server checks them, keeps them in memory, and updates the form with a confirmation. |
| `a2ui_read_feedback` | the agent | Returns the last submission made in this chat, so the agent can read what the person typed. |
| `a2ui_status_card` | the agent | Shows a read-only card: a title, a status and label/value rows. All arguments are optional. |

`a2ui_submit_feedback` declares `_meta.ui.visibility: ["app"]`, so Kiro Crew hides it
from the agent and lets only the rendered form call it.

## Run it

1. Open **MCP Servers**, press **Add**, then **Add your own**, and paste
   `python3 ` followed by the absolute path of
   `docs/guides/assets/a2ui-sample-mcp-server.py` in your checkout. The server is
   on as soon as it is added.
2. Turn on its **Share** switch on the **Sharing** view
   (**Enable MCP sharing**). Routing the server is what lets Kiro Crew render its
   `ui://` app; see [MCP Apps](../../src/kiro_crew/docs/mcp-apps.md). Approve the
   launch it shows.
3. Start a new chat and ask: *"Show me the feedback form."* Fill it in, press
   **Submit**, then ask: *"What feedback did I submit?"* The agent calls
   `a2ui_read_feedback`.
4. Ask: *"Show a status card for the search service, degraded."*

If you get text instead of a form, the server is not routed or its launch is not
approved; the troubleshooting table in
[MCP Apps](../../src/kiro_crew/docs/mcp-apps.md#troubleshooting) lists the causes.

## How it works

```
agent -> a2ui_feedback_form -> text + A2UI messages (application/a2ui+json)
host  -> resources/read ui://a2ui-sample/app.html -> the fixed renderer page
page  -> draws the surface; Submit -> tools/call a2ui_submit_feedback
server-> updateDataModel (the confirmation) -> page updates in place
```

- **One fixed page.** `ui://a2ui-sample/app.html` is the same for every tool. It
  creates an A2UI `MessageProcessor` with the basic catalog, feeds it the A2UI
  messages found in a tool result, and mounts an `<a2ui-surface>`.
- **Actions become tool calls.** A button's `event.name` is the name of an app-only
  tool, and its `context` binds form fields with `{"@path": "/form/name"}`. The
  renderer resolves those paths from the data model, so the tool receives what the
  person typed.
- **Updates are data.** `a2ui_submit_feedback` answers with one `updateDataModel`
  message that sets `/result`, and the surface redraws without being rebuilt.

## What loads from the network

The server opens no listening socket, makes no network request and reads no secret.
The page does load the A2UI renderer, `@a2ui/web_core` and `@a2ui/lit`, from
`https://esm.sh` when it renders, pinned to version `0.17.0`. The server's
`resources/read` reply declares that origin in `resourceDomains` and no other, and the
app frame's policy admits what the app declares. Nothing is vendored, so no notice file changes. Both
packages are Apache-2.0.

The page runs in the MCP Apps sandbox: a null-origin iframe with no storage and no
access to the dashboard. The server keeps the last submission of each chat in memory
only; it is gone when the server stops.

Kiro Crew can run one copy of a server for several chats. The server advertises the
`kirocrew.caller-identity` capability, so the gateway names the chat on each call
(`_meta["kirocrew.caller"].sessionKey`), and a submission reads back only in the
chat it was made in. Your own server needs the same if it keeps anything per person.

The basic catalog's `Icon` component draws with an icon font, which the MCP Apps
policy does not load from outside the dashboard, so the sample uses no icons.

Without `@a2ui/markdown-it`, the renderer logs one console warning and shows `Text`
as plain text. This sample uses no Markdown.

## Change it

- To change a surface, edit `feedback_form_messages` or `status_card_messages`. The
  tests check that every surface has a root, no duplicate ids and no missing child.
- To move the renderer, change `RENDERER_VERSION` and check both surfaces in a chat.
- To add a tool the form can call, give it `_meta.ui.visibility: ["app"]` and name
  it in a button's `event.name`.

The tests are [`test/test_a2ui_sample_mcp_server.py`](../../test/test_a2ui_sample_mcp_server.py).
They run the server as a real child process, including behind the gateway's MCP
Apps interception, but they do not load the renderer from `esm.sh`.
