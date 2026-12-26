"""Story firstrun-terminal-setup, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="builder_id",
    preconditions={"machine": "clean"},
    operator_steps=[
        "Approve the sign-in on the test identity when the agent shows a sign-in page or code.",
    ],
    also={"tier": "nightly", "persona": "new-user"},
)
@agentic.machines("ubuntu-24.04-min", "ubuntu-24.04-server", "macos-arm64")
@agentic.budget(minutes=30)
@agentic.variant(
    "kirocrew-chat-first",
    change="""
        After setup, get the first reply in the terminal with `kirocrew chat` instead of the
        dashboard. Sign in the way it says if it asks. When it asks permission to run a command,
        answer `y` once and `n` once, then leave with Ctrl+C. Signing in must be offered or named in
        one command, both answers must do what they say, and Ctrl+C must end the chat with no
        traceback.
    """,
    known_issues="#31913",
)
@agentic.variant(
    "non-interactive",
    change="""
        Run `kirocrew setup < /dev/null`, as a provisioning script would, instead of answering the
        questions. Setup must finish or stop cleanly, say which steps it skipped and how to finish
        them, and leave an install whose `kirocrew gateway` works. An input that ends early can stop
        setup with "⏭  Setup aborted: <reason>.", then a line "Not finished:" with the steps that
        are left, and the command that finishes them.
    """,
)
@agentic.variant(
    "sandbox-unavailable",
    change="""
        Stock Ubuntu 24.04, whose AppArmor setting restricts unprivileged user namespaces, and a
        normal user with no sudo. Setup asks whether agents may run commands without the agent
        sandbox. The question must say what that means and what the safer fix is (and that it needs
        an administrator). After answering no, setup must end by saying that no agent can run on
        this machine yet, and the dashboard must give the sandbox as the reason, not a generic
        failure. Then run `kirocrew setup` again and answer yes: the first chat must answer, and
        Settings must show that commands run without the sandbox.
    """,
    machines=["ubuntu-24.04-server"],
    known_issues="#31913",
)
def test_firstrun_terminal_setup(tester):
    """Set up from the terminal with kirocrew setup, then the first reply

    As someone who prefers the terminal, I want `kirocrew setup` to ask me only what matters on this
    machine, explain each question and its default, and leave me one command away from a working
    crew, so that I can set Kiro Crew up without reading the docs first.
    """
    tester.play("""
        Run the README's one-line install as a normal user (not root) and read everything it prints.
    """)
    tester.play("""
        Run `kirocrew --help`, find the command that sets Kiro Crew up, and run `kirocrew setup`.
    """)
    tester.play("""
        Answer every question the way a careful new user would. Read it, take the default when the
        question says what the default does, and answer no to anything that would create something
        outside this machine (a cloud crew) or build software.
    """)
    tester.play("""
        When it asks for a workspace folder, first try a relative path such as `work` and read what
        it says. When it asks again, paste a folder path wrapped in double quotes, the way a file
        manager's "Copy as path" gives it. If that is refused too, read why, and give the plain
        absolute path.
    """)
    tester.play("When setup ends, do what its last lines say, in order, and open the dashboard.")
    tester.play("""
        Go through the dashboard's first-run screens with the defaults. Sign in with AWS Builder ID
        when asked and send "Say hello and tell me one thing you can do for me."
    """)
    tester.play("Run `kirocrew doctor` and compare what it says with what setup said it did.")
    tester.play("""
        Run `kirocrew setup` once more, press Ctrl+D at its first question and read what it says.
    """)

    tester.check("""
        Each question says what it is for, what the default is, and where it can be changed later.
    """)
    tester.check("""
        Setup does not ask about things that cannot apply on this machine (building a desktop app
        where there are no sources to build it from, a desktop app on Linux), or says in one line
        why it skips them.
    """)
    tester.check("""
        A quoted path is stored without its quotes. A relative path is refused with the reason, or
        turned into the full path and shown. Nothing is created in a folder the user did not mean.
    """)
    tester.check("""
        Pressing Enter takes the default and Ctrl+D ends setup cleanly, saying what was skipped and
        how to finish later; no answer ends in a traceback.
    """)
    tester.check("""
        Setup's last lines work as written in this shell, and the dashboard does not ask again for
        anything setup already stored, or contradict it.
    """)
    tester.check("The first reply arrives within 60 s of sending it.")
    tester.check("`kirocrew doctor` afterwards shows no red ❌ for anything setup said it set up.")

    tester.look_for("""
        Setup ends with "👻 Done! Run `kirocrew doctor`; when it reports no issues, run
        `kirocrew gateway`." or, when the sandbox cannot run and stays required, with a line that no
        agent can run yet and that `kirocrew doctor` has the fix; record whether it also says how to
        keep the crew running (a service) and how to open the dashboard.
    """)
    tester.look_for(
        'Today setup can ask "Launch KiroCrew on AWS now? [y/N]:"; record whether it says what a cloud crew costs and what it needs before it asks.'  # brand-ok: what the product prints
    )
    tester.look_for("""
        How many questions setup asked, and how many the user could not answer without the docs.
    """)
    tester.look_for("""
        Whether setup or the README says how `kirocrew setup` relates to the dashboard's own
        first-run screens.
    """)
