"""Story crews-bot-workers-and-sessions, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, install and sign in the Claude and Codex harnesses on the machine, create
        a Bot "Scout", and install the browser extra that the dashboard_snapshot tool needs.
        """,
        """
        Prepare a steering file for the Bot that is larger than the steering budget, and a second
        steering file that is a hard link to another file in the data home.
        """,
        """
        Prepare a page whose script block carries a 2 MB inlined library and the text "<body" inside
        the script.
        """,
        """
        Stop the default gateway and start one on a port that is not the default (for example 8890),
        as a pod would, and use that dashboard for the rest of the story.
        """,
        """
        Before the story, make two Bots, "Scout" and "Atlas", and a small git repository at
        ~/projects/demo with one commit. Give Atlas an empty Triggers list.
        """,
        """
        Before the story, give Scout a skill named "weekly-notes" in its skill folder, but do not
        attach it to Scout yet.
        """,
    ],
    known_issues="""
        #8611 #8837 #15521 #20628 #20790 #21136 #21141 #22513 #22622 #23441 #23540 #23562 #23563
        #23567 #23574 #23599 #25074 #25485 #26658 #28931 #29276 #29490 #30220 #30254
    """,
)
@linux
@agentic.budget(minutes=85)
@agentic.variant(
    "codex-bot-claude-worker",
    change="""
        Pin the Bot to Codex and ask for a worker that must run on Claude (the worker's own agent
        file names Claude). The worker must either run on Claude, or the chat must say plainly why
        it cannot; it must never run silently on the wrong harness.
    """,
)
@agentic.variant(
    "three-bots-one-repo",
    change="""
        Repeat the repository step with three Bots at once. Every Bot must get its own worktree, and
        the repository must end with three commits and no lock error.
    """,
)
@agentic.variant(
    "send-to-finished-worker",
    change="""
        Send a message to a worker that finished normally and was never released. It must answer the
        new task and not claim it is gone.
    """,
)
def test_crews_bot_workers_and_sessions(tester):
    """My Bot hands work to workers, and I can follow, approve and close their sessions; my Bot
    hands work to workers, and they keep their skills, folders and sessions straight

    As someone whose Bot delegates to workers, I want each worker to run on the harness, mode and
    kit I set and to show up in the right place, so that I can see what it is doing, answer what it
    asks and trust it to clean up. As a user who lets a Bot delegate to workers, I want each worker
    to get the Bot's skills, its own copy of my repository and a session I can wake again, so that
    delegated work does not fail or clash with another Bot.
    """
    tester.play("""
        Open Scout's profile and find "Agent harness". Read the list, pin one harness, then edit the
        config so the Bot's stored pin names a harness that is not installed here, and look at the
        row and send the Bot a message. Then choose Inherited, and pin Claude. Chat with the Bot and
        ask it to start a worker.
    """)
    tester.play("""
        Start a worker through the Bot, then change the Bot's approval mode and ask the worker to
        write a file in the workspace.
    """)
    tester.play("""
        Ask Scout to use spawn_run once ("Start one sub-agent to say hello"). Open the activity page
        and the team view.
    """)
    tester.play("""
        Turn Dynamic capabilities on. Ask Scout to do something that needs a tool it does not have
        ("Take a screenshot of the Kiro Crew dashboard"), read the card and approve it. Then turn
        the Dynamic capabilities preview off and ask again.
    """)
    tester.play("""
        Ask Scout to propose a change card (for example "Add a skill called notes to yourself") and,
        without answering the first card, ask it to propose exactly the same change again.
    """)
    tester.play("""
        Give Scout the oversized steering file, and then the hard-linked one, and start a chat with
        it each time.
    """)
    tester.play("""
        Ask Scout to call dashboard_snapshot on the Bots page, and then on a template page.
    """)
    tester.play("""
        Ask Scout to save the prepared page with the 2 MB library and the "<body" text in its
        script.
    """)
    tester.play("""
        From the pod-style gateway, ask Scout to dispatch a member ("Ask the planner member to list
        three tasks").
    """)
    tester.play("""
        In Settings → Developer → Feature previews, check the card "Bot sessions on the Bot's
        profile" is off and look at the session lists while Scout's workers run. Turn it on and look
        again.
    """)
    tester.play("Open Scout's profile and its Sessions tab. Read the groups and press a recap.")
    tester.play("""
        Ask Scout to start a worker that must ask you a question and one that needs approval for a
        tool. Look at Scout's chat and at the roster.
    """)
    tester.play("""
        Ask Scout to start a worker, wait until it finishes, and tell Scout to call session_close
        for that worker. Then tell Scout to call session_close on its own chat thread.
    """)
    tester.play("""
        Ask Scout, in its own chat, to write a notes file and a small script in its workspace, and
        read the chat.
    """)
    tester.play("""
        Change Scout's harness to Codex and ask it to start a worker. Open the worker's chat.
    """)
    tester.play("""
        Open Scout's chat and ask it to add the skill "weekly-notes". Then ask Scout "Start one
        worker, ask it to list its skills, and then ask that worker to start a child worker that
        says hello." Read the worker's answer and the child's answer.
    """)
    tester.play("""
        Ask Scout and Atlas, one right after the other and without waiting, "In ~/projects/demo, add
        a file with your own name and commit it." When both finish, run "git worktree list" in
        ~/projects/demo and read the result.
    """)
    tester.play("""
        Ask Scout "Start a worker to count the files in my home folder, wait for it, then release
        it." Look at the session list. Then ask Scout "Send that worker the message: now count the
        folders" and read what Scout says about the worker's state before and after.
    """)
    tester.play("""
        Ask Atlas "Start a worker as the crew named Atlas and have it say hello" (the Bot should use
        spawn_run with crew set to Atlas). Read where the worker shows up.
    """)

    tester.check("""
        The "Agent harness" row offers only harnesses that can run here, with their worker limits.
        Choosing Inherited clears the pin. A stored pin that is not listed shows as unavailable and
        runs are refused with `crewmate_harness_unavailable`, with no fall back to another harness.
        A Claude pin makes the Bot's chat and its workers run Claude.
    """)
    tester.check("""
        After the approval mode changes while the worker exists, the worker uses the new mode on its
        next tool call (it asks, or stops asking, as set).
    """)
    tester.check("""
        A single spawn_run is counted once in the activity page and the team view, and its row is
        labelled as delegated.
    """)
    tester.check("""
        With Dynamic capabilities on, a missing tool brings a request card, and approving it reloads
        the worker with the conversation kept. With the preview off, only one Preview card appears.
    """)
    tester.check("""
        Proposing the same change card twice gives a 409 `duplicate_card` the second time and leaves
        one card on screen.
    """)
    tester.check("""
        A Bot whose steering is over the budget, or is a hard link, still starts; the steering is
        skipped with a note saying so.
    """)
    tester.check("""
        dashboard_snapshot returns the path of a PNG (1280x800 and no larger than 2 MiB) for a
        normal page, and for a template page it answers with a `no_image` reason.
    """)
    tester.check("""
        The page with the 2 MB library and "<body" in a script saves, because the cap is 3 MiB and
        the skeleton scan skips script and style blocks.
    """)
    tester.check("""
        On a gateway with a non-default port, member dispatch works and does not fail with
        `caller_unidentified`.
    """)
    tester.check("""
        With the preview off, worker sessions still show in the person's lists. With it on, they
        leave those lists and show on the Bot's profile; the preview is off by default.
    """)
    tester.check("""
        The Sessions tab groups the Bot's sessions, and a recap expands in place, without leaving
        the tab.
    """)
    tester.check("""
        A worker's approval or question shows in the Bot's chat, and the Bot's roster row carries a
        badge until it is answered.
    """)
    tester.check("""
        A worker that finishes and is closed with session_close closes without asking, and
        session_close on the Bot's own thread is refused with a reason.
    """)
    tester.check("""
        Notes and scripts the Bot writes in its own chat do not produce "N files changed" chips in
        that chat.
    """)
    tester.check("""
        A worker started by a Bot on Codex starts on Codex, and its chat opens without a
        `capability_harness_unsupported` error.
    """)
    tester.check("""
        The worker lists "weekly-notes" among its skills, and the child worker starts and says
        hello, with no "agent_workspace_mismatch" error anywhere.
    """)
    tester.check("""
        Scout and Atlas each work in their own git worktree of ~/projects/demo, both commits exist,
        and neither Bot overwrote or blocked the other.
    """)
    tester.check("""
        After the release, the session status shows "released"; sending the worker a message brings
        it back and it answers the new task.
    """)
    tester.check("""
        The worker starts, even though Atlas has no triggers set, and it appears as one of Atlas's
        own workers.
    """)

    tester.look_for("Whether a refused run names the harness and how to fix it.")
    tester.look_for("""
        Whether the roster badge clears by itself once the worker's question is answered.
    """)
    tester.look_for("Which port the worker's links point to on the non-default gateway.")
    tester.look_for("A worker that says it lacks a skill the Bot has.")
    tester.look_for("Two Bots writing into the same working folder.")
