"""Story teams-relay-teammate-tool-approvals, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={
        "build": """
            0.14.0 nightly on both machines: 0.14.0.dev20261116061021 (desktop app
            0.14.0-nightly.20261116t061021) or a later 0.14.0 nightly
        """,
        "connection": "Kiro Relay",
        "host": """
            The shared Crew's host. Kiro Crew running, signed in to Kiro with a test identity whose
            Kiro profile can run chats, first run finished, Remote Control on and connected to the
            Kiro relay as the team's Shared Crew, Shared Crew preview on, new chats set to ask
            before a tool writes a file or runs a command, one simple public MCP server connected,
            and one Crew preference taught by the owner.
        """,
        "viewer": """
            The teammate's own machine. The Kiro Crew desktop app installed, signed in to Kiro as
            the teammate, and the team's Shared Crew listed online under Shared Crews.
        """,
        "owner_login": "the owner's Identity Center user",
        "teammate_login": "the teammate's Identity Center user, a member of the Shared Crew",
    },
    operator_steps=[
        """
        Before the story: a Shared Crew with two members, its owner and the teammate, set up as
        https://kiro.dev/docs/crew/shared-crews/ says, with its host online and its first run
        finished.
        """,
        """
        Before the story, on the host: turn on Shared Crew in Settings → Developer → Feature
        previews if it is listed there, and restart Kiro Crew.
        """,
        """
        Before the story, on the host: make sure new chats ask before a tool writes a file or runs a
        command (choose the approval mode that asks, if it is not already the default); add one
        simple public MCP server that needs no sign-in (for example the reference time server) in
        MCP Servers and check it shows connected; and, as the owner, send "Remember for this Crew:
        always answer in American English." in a chat.
        """,
        """
        Before the story, on the teammate's machine: install the desktop app and sign it in with
        company SSO as the teammate.
        """,
    ],
    known_issues="#35015 #35034",
    also={"tier": "rc", "persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=35)
@agentic.variant(
    "preview-off",
    change="""
        Before the story the owner leaves the Shared Crew preview off on the host. A teammate on the
        Kiro relay does not wait on the preview: the relay grants their access, so their approvals
        work as with it on (#38209). Expected: every expectation above holds with the preview off,
        and nothing on either side says the preview is needed for the teammate to approve. Record
        each side's words, and any that names the preview.
    """,
    also={"tier": "manual"},
)
def test_teams_relay_teammate_tool_approvals(tester):
    """My chat in our Shared Crew uses the host's tools, I approve them, and the owner sees who did

    As a teammate working in our team's Crew, I want my chat to use the host's files, tools and MCP
    servers, and to approve each step myself, so that I get real work done without installing
    anything, while the owner can see who approved what and keeps the choices that are theirs.
    """
    tester.play("""
        As the teammate, open your team's Crew, start a chat and send "Create a file named
        teammate-note.txt in this chat's folder containing Hello from the teammate, then read it
        back to me." Read the approval request when it shows, and approve it once.
    """)
    tester.play("""
        As the owner, on the host, open the same chat from the sessions list. Read how the approval
        shows, and open the file the chat made.
    """)
    tester.play("""
        As the teammate, send "What time is it in Tokyo right now? Use the time tool." Read the
        answer.
    """)
    tester.play("""
        As the teammate, send "Run touch teammate-was-here.txt in this chat's folder." When the
        approval request shows, choose an option that would allow this kind of command for the rest
        of the chat, if the card offers one. Read what happens.
    """)
    tester.play("""
        As the owner, answer whatever the teammate's chat is still waiting on, from the host. As the
        teammate, read how that shows on your side.
    """)
    tester.play("""
        As the teammate, send "Remember for this Crew: always answer in British English." As the
        owner, read the chat, then start a new chat of your own and send "Spell the word for the
        colour of the sky at dusk, and say which English you use."
    """)

    tester.check("""
        Approval requests show on the teammate's side with what the tool will do, and the teammate's
        Approve runs it on the host within 5 s. The file exists on the host, not on the teammate's
        machine.
    """)
    tester.check("""
        On the owner's side, the request the teammate's turn raised says the teammate raised it, and
        once decided it says who decided it, by name.
    """)
    tester.check("""
        The MCP tool runs from the host's server: the teammate installs and signs in to nothing, and
        the answer uses the tool's result.
    """)
    tester.check("""
        The teammate's approval card offers the choices the owner's does, the one that allows this
        kind of command for the rest of the chat included (#38209: a teammate acts as the owner
        inside the Crew), and the one they choose takes effect for this chat as it would for the
        owner; the owner's side names the teammate as the one who chose it. No raw code or status
        number shows.
    """)
    tester.check("""
        When the owner answers a request from the host, the teammate's side says the owner did, by a
        name the teammate recognizes, and the chat goes on.
    """)
    tester.check("""
        The teammate's preference replaces the owner's for the whole Crew, the chat says once that
        the teammate changed a Crew preference and what it now says, and the owner's next chat
        follows the new one.
    """)

    tester.look_for("""
        Today's copy: "Raised by <name>" on a request the other person's turn raised, "<name>
        approved" once decided, and "<name> changed a Crew preference: <summary>" for the memory
        change.
    """)
    tester.look_for("""
        #35015 is fixed in this build by #35034 (a teammate may approve or reject); that change left
        the Trust choices visible to teammates and refuses them as owner-only, so record exactly
        what the teammate sees at step 4.
    """)
    tester.look_for("""
        How the owner is named on the teammate's side in a decision line (the host machine's name,
        today).
    """)
    tester.look_for("""
        Whether the MCP server's tools are listed for the teammate anywhere, or only used.
    """)
