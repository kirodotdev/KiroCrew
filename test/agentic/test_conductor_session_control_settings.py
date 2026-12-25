"""Story conductor-session-control-settings, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P0",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, sign Kiro Crew in with default config (do not touch session_control). Have
        two models available to the user, called X and Y here (any two different models in the
        picker).
        """,
    ],
    known_issues="""
        #8375 #8571 #25866 #14049 #14223 #15422 #18222 #6146 #7160 #15718 #12219 #24653 #8335 #15428
    """,
)
@linux
@agentic.budget(minutes=50)
@agentic.variant(
    "owner-chat-dispatch",
    change="""
        Connect a Discord or Telegram bot (operator sets it up with a test bot) and, as the owner,
        DM the bot "Make one worker that lists ~/projects/demo and report back to me." The dispatch
        must be allowed from the owner's DM session, the DM session must own the work ledger and the
        worker must be listed on it, and the DM session must be able to read the crew log. A message
        from anyone who is not the owner must not be able to dispatch.
    """,
    known_issues="#13522 #13618",
)
def test_conductor_session_control_settings(tester):
    """What a conductor may do to sessions follows my settings: models, folders, approvals and who
    is allowed

    As a user who lets a conductor create and manage sessions, I want the session tools to work out
    of the box, follow the model and approval choices I make, and obey the switches I turn off, so
    that I stay in control of what runs.
    """
    tester.play("""
        Open a new chat with an agent that has the Dashboard tools (kirocrew-dashboard) mounted, on
        default config. Tell it: "Create a new session called probe with session_create."
    """)
    tester.play("""
        Start the default Conductor, whose approvals are set to trusted. Ask it to dispatch a worker
        that writes a file and runs a shell command. Watch whether the worker asks you to approve
        anything. Then change the conductor's approval mode to ask-every-time and dispatch another
        worker the same way.
    """)
    tester.play("""
        Ask the conductor: "Create a session with model X, then later set that idle session to model
        Y, then set it to the model 'no-such-model'." Send each worker a message after each change
        and read which model answered.
    """)
    tester.play("""
        Ask the conductor to change only the reasoning effort of an idle session (give no model)
        with session_set_model, and send the session a message.
    """)
    tester.play("""
        Ask a chat to close its own session with session_close (it must say it is closing itself).
        Then open the History list and look for the session.
    """)
    tester.play("""
        Make a folder called Experiments in the sidebar. Ask the conductor: "Create a session in the
        folder Experiments, then close it."
    """)
    tester.play("""
        In the conductor chat, let a tool call wait for your approval and approve it with Always
        allow. Restart the gateway, reopen the same conductor chat, and run the same tool call
        again.
    """)
    tester.play("""
        Open Developer, Config and set "session_control" to the text "false" in quotes (as a string,
        not false). Restart the gateway. In a chat with the Dashboard tools, ask it to create a
        session, then ask the default Conductor to dispatch a worker.
    """)
    tester.play("""
        Create a scheduled job (Schedule page) that asks its agent to create a session called
        nightly and send it "hello". Run the job now and read the result.
    """)
    tester.play("""
        In a chat that did not create session probe, tell the agent: "Set the colour of the session
        probe to red with session_set_color."
    """)

    tester.check("""
        session_create works with no extra setting: the session probe appears. Session control is on
        by default.
    """)
    tester.check("""
        With the conductor trusted, the worker runs its file write and shell command without an
        approval prompt. After the conductor's mode is changed to ask-every-time, the next worker
        follows the new mode and shows an approval prompt for the shell command.
    """)
    tester.check("""
        The new session starts on model X and answers on X. After session_set_model to Y, its next
        turn is on Y. The bad id is refused with model_rejected and the session keeps Y.
    """)
    tester.check("""
        The effort change applies from the session's next turn, and the model name stays the same.
    """)
    tester.check("""
        The tab closes when the agent closes its own session, and the session is still listed in
        History where it can be restored.
    """)
    tester.check("""
        The new session lands inside the folder Experiments and, after session_close, the session is
        archived and no longer in the open tabs.
    """)
    tester.check("""
        The approval you gave is still there after the restart: the same tool call runs without
        asking again.
    """)
    tester.check("""
        With session_control set as the text "false", the session tools are refused with a message
        that says session control is off, and the owner's Conductor still dispatches the worker.
    """)
    tester.check("""
        The scheduled job is allowed to create the session and send it the message; it shows up in
        the list and the job's result says so.
    """)
    tester.check("""
        Setting the colour of a session the caller did not create is refused with a message that
        says so; the colour does not change.
    """)

    tester.look_for("""
        Whether the dashboard says which model and effort a session was started with.
    """)
    tester.look_for("""
        Whether the refusal text for session_control tells the user which setting to change.
    """)
