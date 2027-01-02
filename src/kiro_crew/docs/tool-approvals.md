# Tool approvals: auto-approve one MCP tool so it stops asking

In Normal mode Kiro Crew asks you to authorize each MCP tool call the agent does
not already pre-approve ([Security model](security-model.md#interactive-approval)). To stop one
tool asking without Trust mode, for example a Slack server's search, turn on
**Always allow** for that tool in the dashboard. Every other tool keeps asking, and Kiro Crew still
checks each call of that tool against its safety rules. This page also covers
the settings that look like they should auto-approve a tool but do not.

## Who decides a call

In a Kiro Agent chat, Kiro Agent checks a tool call first, with its permission rules. A deny
stops the call. An allow runs it at once, and Kiro Crew is not asked. An ask goes to Kiro Crew,
which runs its own checks and then your chat mode. If they leave the decision to you, you get
an approval card. Among Kiro Agent's rules the strictest wins, wherever it lives: deny beats
ask, and ask beats allow.

The picture on **Settings → Security → How approvals work** shows this with example rules, one per
scope. The ball is one tool call. The height of a pin is its rule (none, evaluate, allow, ask,
deny), and the beam rests on the strictest. It leaves out preset allows and explicit asks
under Approve for me, the card for your own deny rules, Kiro's protected paths, shell commands
in an untrusted workspace, and sub-agents.

## Approve for me and a chat's first message

Under Approve for me, Kiro Agent judges each call, and a safe one runs without a card. In a
chat's first message, a command that deletes, uploads, sends or stops something shows a card
all the same, because the agent may have read that step in a file or on a page. To run it
without a card, write the command itself in your message: "Delete the folder old:
`rm -rf old`". Words alone ("delete the folder old", "push it", "undo my change") show a
card, and so does a command you add while the agent works on that message. Getting a page shows
one only when the shell fills in a part of the address or a header that can hold a secret, such
as `$TOKEN` or the content of a file, and not for the date or your kind of machine. Kiro Agent alone
judges what a script does once it runs, what an unknown container image does, and a number that
means a stop, such as a size of zero. In a later message it reads all that you wrote, so
its answer counts for these commands too.

## Always allow one tool

Either of these turns it on, and the next call no longer asks. No restart is
needed.

- **In MCP Servers** (`/mcp`): open the server's details and choose
  **Always allow** for the tool.
- **On the approval card** in a chat: open **Trust** on the card and choose
  **Always allow this tool**. This call runs, and later calls of the tool do not
  ask.

Both set the same rule. To make the tool ask again, choose **Ask** for it in MCP
Servers, or, for a tool no server's list shows, turn it off in the list under the
servers.

A server you add in MCP Servers runs all its tools without asking, so they say
**Always allow** from the start. Choose **Ask** for a tool you want to be asked about.
The server's other tools stay as they are, also after you switch it off and on again.
**Ask** is greyed out where something else allows the tool: Kiro Crew's own server, an
app's, a pattern in `hooks.auto_approve_tools`, or the file of another default agent you
chose. The line above the tools names the file; change it there to be asked. A rule in
your own `permissions.yaml` is not read here, so a tool it allows can say **Ask** and
still run.

An update can give a server new tools. They run without asking too, unless you turn on
**Ask first for tools added later** above the server's tools. Then only the tools that say
**Always allow** run without asking, and a new one asks until you choose **Always allow**
for it. The choice stays after a restart and after you switch the server off and on. Turn
the server on before you change it. You can also turn it on for a server that has no tools
yet. A few tool names, such as `docs:search` or `files/read`, can't keep **Always allow**
with it. The page names them: set each one to **Ask** or **Off** first.

A pattern of your own in `hooks.auto_approve_tools` still counts for new tools that match
it. The page names those patterns under the switch, with any pattern that holds some of
their tools back.

If Kiro Crew can't read the choices it saved for a server, they approve none of its tools.
The server keeps working, its tools ask, and the page says so above the tools. Turn on
**Ask first for tools added later** there to save new choices, then review the rules and choose
**Always allow** for the tools you want.

Always allow covers one tool by its exact name. When it is greyed out, the
reason is shown above the tool list (on the card, under the choice). For
example, Kiro Crew's own tools never take this grant (the default agent already
pre-approves many of them; see
[Security model](security-model.md#interactive-approval)), and neither does a
server your settings say must ask before every call.

## Many tools at once on KAS: a `permissions.yaml` rule

Prefer Always allow. Use a rule file only when you need a pattern, such as
every tool whose name starts with `get_`. A rule here lets KAS run the tool
without asking Kiro Crew first, so Kiro Crew's own checks on those calls are
skipped.

KAS reads its permission rules from one file in your home folder:

| System | File |
|---|---|
| macOS, Linux | `~/.kiro/settings/permissions.yaml` |
| Windows | `%USERPROFILE%\.kiro\settings\permissions.yaml` |

While **Stop the agent from editing its own permission rules** is on (**Settings →
Security → Safety switches**), the agent's file-editing tools can't change this file.

Create the file if it does not exist, and add one `allow` rule for `mcp`:

```yaml
rules:
  - capability: mcp
    effect: allow
    match:
      - slack/search
      - slack/get_messages
      - slack/get_thread
```

- Each `match` entry is `<server>/<tool>`, with no leading `@`. The server is
  the MCP server's name as listed under **MCP Servers** (`/mcp`); the tool is
  the tool's own name.
- `*` matches any characters: `slack/get_*` allows every tool whose name starts
  with `get_`. `slack/*` allows the whole server, write tools included, so list
  read tools one by one instead.
- KAS rereads the file when it changes, so no restart is needed.
- A `deny` rule anywhere wins over an `allow`. Rules with `effect: ask` keep
  asking.
- In a chat on **Approve for me**, the two Computer Use tools that only look,
  `kirocrew-computer/computer_get_state` and `kirocrew-computer/computer_list_apps`,
  go through Kiro Crew's own checks even when a rule here, or the agent's own, allows
  them. So a look that `hooks.confirm_tools` names asks you there.
- `~/.kiro/settings/permissions.json` with the same `{"rules": [...]}` shape
  works too. When both exist, a non-empty `permissions.yaml` is the one read.
- If the file does not parse, KAS ignores its rules and every tool asks again.
  Check the indentation first.

A rule in this file lets a tool run without asking you, so it is your decision
to make. Ask the agent for the exact lines, then add them to the file yourself.

**Shell rules.** The file can also hold `shell` rules. When the command line
the agent sends matches a shell `allow` rule, KAS can run it without asking
Kiro Crew, so the call skips Kiro Crew's tool gate: no approval card, and none
of the gate's checks on the command. The exception is an explicit `ask` that
Kiro Crew adds for the agent's shell, because it outranks an `allow` in your
file. Kiro Crew adds one, for example, while a
`preToolUse` hook covers the shell, or when the agent's spec limits the shell
in a way that only Kiro Crew's gate checks. A shell rule pins only the command
line it matches, not what that line runs: an exact rule for
`python3 /opt/tools/report.py` does not pin what the script holds, the
interpreter, its libraries or the tools the script starts. Like an `mcp` rule,
a shell rule is your decision to make.

## What does not stop the approval prompts

- **`allowedTools` in `~/.kiro/agents/kirocrew.json`.** Kiro Crew writes that file
  itself and rewrites it on every gateway start, so a hand edit is lost.
- **`autoApprove` on a server in `mcp.json`.** Kiro Crew can withhold it, for
  example while **Ask me before running tools set to auto-approve in a tool server's
  settings** is on (**Settings → Security → Safety switches**), under your
  organization's policy, or for a server it shares through its own MCP gateway. A withheld grant is recorded only in Kiro Crew's security
  event log (`mcp_auto_approve_withheld`); nothing in the chat says so, and the
  tool keeps asking.
- **Trust mode** stops most prompts in the chat, not one tool's. Use it only
  when that is what you want. It still asks once for a cloud command that cannot be
  undone, a command that one of your denied-command rules refuses, and a call under a
  limit your Bot asks you about first. Your yes covers that kind of call until the
  chat ends or Kiro Crew restarts, and the card's button says so, for example
  **Allow for this session: all aws ec2 commands** or **Allow for this session: file
  permission changes**. A few rules held for you (wiping a disk or a home folder, a push that can
  reach a protected branch, a reverse shell) ask on every call, on YOLO too, with
  **Allow once** only. An MCP question that asks you to type or pick something and a
  sign-in link also wait for you. See
  [What Trust and YOLO ask](security-model.md#what-trust-and-yolo-ask) and
  [Blocked commands](blocked-commands.md). Avoid it in Codex chats: a command
  that runs there can read every file Codex reads, including Codex's sign-in
  file `~/.codex/auth.json`, and Trust mode lets every such command run without asking you.

To change what a server can do at all, rather than whether it asks, use
**MCP Servers** (`/mcp`); see [Connections](connections.md).
