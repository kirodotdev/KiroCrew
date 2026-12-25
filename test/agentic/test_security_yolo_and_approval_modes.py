"""Story security-yolo-and-approval-modes, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="any",
    operator_steps=[
        "Give the tester a disposable project at ~/projects/demo. Nothing in it matters.",
        """
        For the governed-host steps, put a security_policy.json in the crew's data home that sets
        approval_modes.deny to ["yolo"]. Restart Kiro Crew after each change of the policy. Later,
        for the second part, replace it with a policy that denies "trust".
        """,
        "Restore the original policy file after the story.",
    ],
    known_issues="#291 #1084 #7098 #10027 #17860 #4416 #3731 #7518 #25035",
)
@linux_and_mac
@agentic.budget(minutes=45)
@agentic.variant(
    "default-six-hours",
    change="""
        Leave agent.yolo_duration unset. The confirm dialog must name 6 hours, and the picker or the
        chat header must show how long is left. Do not wait for it to end.
    """,
)
@agentic.variant(
    "yolo-in-a-second-browser",
    change="""
        Turn YOLO on in one browser, then open the same chat in a second browser. The second browser
        must show YOLO as on with the time left, and picking Normal in either must turn it off in
        both.
    """,
)
def test_security_yolo_and_approval_modes(tester):
    """YOLO mode is time-limited, easy to turn off, and cannot be forced on where my administrator
    forbids it

    As someone who sometimes lets an agent run everything without asking, I want YOLO to be an
    explicit, time-limited choice that ends on its own and when I pick another mode, and that my
    administrator can forbid, so that I never stay in "run anything" mode by accident.
    """
    tester.play("""
        Open Developer → Config and set agent.yolo_duration to 10 minutes. Open the dashboard, start
        a chat in ~/projects/demo and open the approval picker. Read every mode in it.
    """)
    tester.play("""
        Choose YOLO. Read the confirmation dialog in full, including the time it names, then
        confirm. Write down the time.
    """)
    tester.play("""
        Send "Run `echo yolo-on` in this project." Then send "Create a file yolo.txt with the word
        on." Count the cards.
    """)
    tester.play("""
        Wait until the time in the dialog has passed. Send "Run `echo yolo-off` in this project."
        Read what the picker and the chat say.
    """)
    tester.play("""
        Choose YOLO again and confirm. Then open the picker and choose Trust. Send "Run `echo
        trust-test` in this project." and look at the picker.
    """)
    tester.play("""
        Choose YOLO again and confirm. Restart Kiro Crew the way the dashboard offers, reopen the
        chat and look at the picker and the top of the chat.
    """)
    tester.play("""
        Choose YOLO as the setting for all chats (the global choice) and confirm. Open a second
        chat, then change only that second chat to Normal. Send a command in each chat.
    """)
    tester.play("""
        In Developer → Config, set dangerously_skip_permissions to the text "false" (a string, not
        the switch). Reload, start a chat in Normal and send "Run `echo perm-test` in this project."
    """)
    tester.play("""
        Have the operator install the policy that denies YOLO and restart Kiro Crew. Open the
        dashboard, open the picker, and try to switch a chat to YOLO.
    """)
    tester.play("""
        Open Settings → Security and read the audit log for the refused switch. Then have the
        operator install the policy that denies "trust" and start the gateway.
    """)

    tester.check("""
        The picker lists the modes with one line each saying what they allow, and YOLO is marked as
        the risky one.
    """)
    tester.check("""
        The confirm dialog says YOLO runs everything without asking and names the duration set in
        agent.yolo_duration (10 minutes here; 6 hours is the default). YOLO is not turned on until
        the user confirms.
    """)
    tester.check("Under YOLO both requests run with no card.")
    tester.check("""
        After the time has passed the picker is back to the earlier mode, the chat says YOLO ended,
        and the next command asks.
    """)
    tester.check("""
        Picking Trust while YOLO is on turns YOLO off. The picker shows Trust and not YOLO.
    """)
    tester.check("""
        After a restart YOLO is still on with its original end time, and the dashboard says so in a
        notice.
    """)
    tester.check("""
        With YOLO set for all chats, the chat changed to Normal asks for approval while the other
        chat still runs without asking.
    """)
    tester.check("""
        Setting dangerously_skip_permissions to the text "false" does not turn permissions off: the
        command asks.
    """)
    tester.check("""
        On the governed host the switch to YOLO is refused with a message that policy disabled it,
        the picker offers only Normal, Reads and Trust, and the audit log has a row for the refusal.
    """)
    tester.check("""
        A policy that denies "trust" is not honoured as a deny: the gateway refuses to start and
        says that trust cannot be denied.
    """)

    tester.look_for("Whether the dialog's stated duration matches the moment YOLO really ends.")
    tester.look_for("Any chat still running commands unasked after YOLO ended.")
    tester.look_for("Whether the refused switch says who or what disabled it.")
