# Conductor rules and worker guidance

Two kinds of plain markdown files let you steer a conductor chat and its
workers without changing any agent. Both work only while
**Settings → Developer → Feature previews → Worker guidance for conductor
chats** is on. Off, Kiro Crew reads neither.

Each file only adds text to a prompt. It cannot give a conductor or a worker a
tool, an MCP server, a model, an approval, a sandbox tier or a memory change.

## Where the files go

Both kinds live in two places, called layers. The global layer is your Kiro
Crew data folder (`~/.kiro/crew` by default, or `$KIROCREW_HOME` when you set
it). The workspace layer is the `.kiro/crew` folder in the conductor chat's
workspace.

| File | Global layer | Workspace layer |
|---|---|---|
| Conductor rules | `~/.kiro/crew/conductor.md` | `<workspace>/.kiro/crew/conductor.md` |
| Worker guidance | `~/.kiro/crew/workers/<name>.md` | `<workspace>/.kiro/crew/workers/<name>.md` |

## conductor.md: rules for the conductor

`conductor.md` is plain markdown with no front matter. Kiro Crew adds it after
the conductor's own prompt, under a heading that names the file's path.

- The global file reaches every chat on a built-in conductor: the conductor
  mode conductor and the other conductors Kiro Crew ships. A custom agent you
  set as the conductor mode agent does not read it.
- The workspace file reaches the chats on a built-in conductor whose workspace
  is that folder.
- When both exist, a conductor reads both: the global file first, then the
  workspace file.
- A conductor chat reads the files when it starts. An edit reaches conductor
  chats started after it.
- An empty file, a link, a file over 32 KB or one not saved as UTF-8 is not
  read.

The worker guidance chip on the conductor Board's Status view lists both
places, says whether each file is found, and says who it reaches. A file that
is there but cannot be read is shown as an error.

A short example:

```markdown
# How I want work split

- Keep each work item to one pull request.
- Run the repository's own test command before you report done.
- Ask me before you add a new dependency.
```

## workers/: guidance a conductor can hand a worker

Each file in a `workers/` folder is one named piece of guidance. It starts
with front matter that names it and says what it is for, then the text the
worker gets:

```markdown
---
name: test-writer
description: Writes and runs tests for the change.
---

Add one small test for each new branch. Run only the tests near the change.
```

- `name` must match the file name without `.md`, in lower-case words joined
  by hyphens (`test-writer.md` → `test-writer`).
- `description` is what the conductor reads to choose a file.
- Any other front matter key is ignored and listed as ignored on the chip.
- A workspace file replaces a global file with the same name.

The chip lets you tick which files this chat's conductor may hand out, and pick
one for tasks where the conductor names none. When the conductor dispatches a
`kirocrew-worker` task with that guidance, the worker gets the file's text
after its own prompt. Each Board item shows the name of the guidance it got.
A guidance edit reaches the next task the conductor hands out.

## See also

- [Work Ledger](work-ledger.md): how a conductor dispatches workers.
- [Steering, Prompts & Hooks](steering-and-hooks.md): standing files every
  chat reads.
