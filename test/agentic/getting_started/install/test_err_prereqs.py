"""Story err-install-prereqs, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    preconditions={"machine": "clean"},
    operator_steps=["Approve the sign-in with the test identity, if the story gets that far."],
    variants_only=True,
    also={"tier": "nightly", "persona": "new-user"},
)
@agentic.machines("ubuntu-24.04-min")
@agentic.budget(minutes=20)
@agentic.variant("no-unzip", change="unzip is not installed.", known_issues="#22582")
@agentic.variant(
    "no-tzdata",
    change="""
        No system time zone database (the OS tzdata package is absent). Kiro Crew has shipped the
        tzdata Python package since 0.11.0 (#22581, fixed), so the first chat turn and scheduled
        jobs must work without the OS package, and nothing should ask the user to install it.
    """,
    known_issues="#22581",
)
@agentic.variant(
    "no-openssl",
    change="""
        openssl is not installed. Today the installer stops with "openssl is required to verify the
        signed manifest"; check it also says how to install it.
    """,
)
@agentic.variant(
    "path-missing",
    change="""
        ~/.local/bin is not on PATH. Today the installer says "Add $BIN to your PATH first (e.g. add
        it in your shell profile)." with no command; the story expects a copy-paste line for the
        user's shell.
    """,
    machines=["macos-arm64"],
)
@agentic.variant(
    "old-glibc",
    change="""
        The distro is below the supported glibc. The installer must refuse up front with the
        supported list, not fail inside pip.
    """,
    machines=["old-glibc"],
    known_issues="#29740",
)
@agentic.variant(
    "windows-git-bash",
    change="""
        Run the one-line install in Git Bash on Windows. Today it hits "no pinned uv build for …";
        the story expects a clear "use the Windows installer" pointer.
    """,
    machines=["windows-11"],
)
@agentic.variant(
    "low-disk",
    change="""
        The disk holding the home folder has less free space than the install needs (fill it to
        about 300 MB free first). The installer must refuse up front, say how much space it needs
        and where, and leave nothing half-installed.
    """,
    machines=["ubuntu-24.04-server"],
)
def test_err_install_prereqs(tester):
    """Install on a machine missing something Kiro Crew needs

    As a new user on a minimal or unusual machine, I want the installer to tell me exactly what is
    missing and how to add it, so that I can fix it in one step instead of debugging a
    half-installed tool.
    """
    tester.play("Remove or hide the one prerequisite the variant names, before the story starts.")
    tester.play("""
        Run the README's one-line install and follow its next steps toward a first reply.
    """)
    tester.play("""
        When something fails, read the message and do what it says. Count how many attempts it takes
        to get past it.
    """)

    tester.check("""
        The failure appears at install time, before the user reaches the dashboard, when the
        installer can know about it.
    """)
    tester.check("""
        The message names the missing thing and gives the exact command to add it on this distro.
    """)
    tester.check("After adding it, re-running the same command succeeds without cleanup.")
    tester.check("Nothing is left half-installed (no dangling command on PATH that fails).")

    tester.look_for("Messages that appear only later, at the first chat, and what they say.")
