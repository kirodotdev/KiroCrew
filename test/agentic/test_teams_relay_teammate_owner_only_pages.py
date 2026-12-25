"""Story teams-relay-teammate-owner-only-pages, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
            Kiro relay as the team's Shared Crew, Shared Crew preview on, with one scheduled job,
            one MCP server, one Bot named Helper and the light theme, all set by the owner.
        """,
        "viewer": """
            The teammate's own machine. The Kiro Crew desktop app installed, signed in to Kiro as
            the teammate, the team's Shared Crew listed online under Shared Crews, and the app's own
            theme dark.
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
        Before the story, as the owner on the host: create a daily scheduled job on the Schedule
        page ("Every day at 08:00, list yesterday's sessions."), add one simple MCP server in MCP
        Servers, create a Bot named Helper on the Bots page, and set the light theme. Note all four
        for step 8.
        """,
        """
        Before the story, on the teammate's machine: install the desktop app and sign it in with
        company SSO as the teammate, and set its own theme to dark.
        """,
    ],
    known_issues="#32031 #32103 #34760 #34115",
    also={"persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=35)
def test_teams_relay_teammate_owner_only_pages(tester):
    """In our Shared Crew I can tell what is mine to change and what only the owner can

    As a teammate in our team's Crew, I want every page I open to let me do what a teammate may do
    and to say plainly what only the owner can change, so that I am not met with errors, retry
    buttons that never work, or settings that look saved and are not.
    """
    tester.play("""
        As the teammate, open your team's Crew. Stay on its first page for 30 seconds and look at
        the sidebar, the top bar and the composer for any notice.
    """)
    tester.play("""
        In the Crew's window, open Settings and change the theme to dark. Then change one Chat
        setting. Read what each does.
    """)
    tester.play("In Settings, open Secrets, Remote Crew and People in turn, and read each.")
    tester.play("Open Apps from the rail if it is there, and any app it lists.")
    tester.play("""
        Open the Schedule page. Read the owner's job. Try to create a job "Every weekday at 09:00,
        summarise yesterday's chats.", and to pause the owner's job.
    """)
    tester.play("Open MCP Servers. Read the list and try to turn the owner's server off.")
    tester.play("""
        Open the Bots page. Read what it offers you (New bot, Import from file). Open Helper and try
        to change its rules.
    """)
    tester.play("""
        As the owner, on the host, reload the dashboard and check the theme, the Schedule page, MCP
        Servers and Helper's rules. As the teammate, look at your own app's main window and its
        theme.
    """)

    tester.check("""
        At rest the Crew's window shows no red notices and no Try again that can never work:
        deliberate refusals read as permissions, not failures.
    """)
    tester.check("""
        Every control a teammate is offered works, as it does for the Crew's owner (#38209: a
        teammate acts as the owner inside the Crew); the few the machine owner keeps (the Crew's own
        secrets and credentials, its remote crews, and who may reach the Crew) are not offered to
        the teammate or say plainly, before or when used, that only the Crew's owner can change
        them, in plain words with no status code or "owner_only"; nothing looks saved that was not.
    """)
    tester.check("""
        Apps are offered to the teammate and open as they do for the owner. Secrets and the Crew's
        remote crews either are not offered to the teammate or say plainly that they stay with the
        Crew's owner, and People lets the teammate read who is in the Crew but not invite or remove
        anyone; none shows a blank page.
    """)
    tester.check("""
        The teammate can read the Crew's scheduled jobs and MCP servers, make the weekday job, pause
        the owner's job and turn the owner's MCP server off, as the owner can; each change shows at
        once and stays.
    """)
    tester.check("""
        On the Bots page the teammate can make a new Bot and import one from a file, and can open
        Helper and change its rules, as the owner can; the change is saved.
    """)
    tester.check("""
        On the host, after the reload, the owner sees each change the teammate made in the Crew's
        window: the Crew's theme, the new job and the paused one, the MCP server off and Helper's
        new rules, each named as the teammate's where the page says who changed it. The teammate's
        own app keeps its own theme: nothing done in the Crew's window changed the teammate's app.
    """)
    tester.check("""
        In the Crew's window, Settings → Remote Crew shows the teammate none of the host's Remote
        Crew management controls: no switch that turns remote crew management on, no Add remote
        crew, and no Connect, Diagnose, Edit settings or Remove on any of the host's Remote Crews.
        Those stay with the machine owner, on the host, and the host's Remote Crews are never listed
        as if they were the teammate's.
    """)

    tester.look_for("""
        Today's refusals of what stays the machine owner's read "Crew's local tokens and secrets
        aren't available through the relay." and "Instances can't be managed through the relay.",
        and an owner-only write is refused with "owner_only". Record which of these the teammate saw
        as text, and where, and any page that still refuses a teammate what #38209 opened to them
        (apps, Bots, scheduled jobs, MCP servers, settings).
    """)
    tester.look_for("""
        #32031 is fixed in this build by #32103 for the reads a teammate meets at rest; a red banner
        or Try again at rest is a regression of that fix.
    """)
    tester.look_for("""
        #34760 set what a teammate may do with Bots (New bot yes, Import from file no, rules
        owner-only) and #34115 asked for teammates to edit and run shared scheduled jobs; #38209
        (built 2026-11-18 or later) lets a teammate do both, as the owner.
    """)
    tester.look_for("""
        Which Settings tabs a teammate is shown at all, and whether any says it is the owner's.
    """)
