"""Story teams-relay-teammate-attachments, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
            Kiro relay as the team's Shared Crew, Shared Crew preview on.
        """,
        "viewer": """
            The teammate's own machine. The Kiro Crew desktop app installed, signed in to Kiro as
            the teammate, the team's Shared Crew listed online under Shared Crews, and two files in
            ~/Pictures and ~/Documents the operator made for the story.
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
        Before the story, on the teammate's machine: install the desktop app and sign it in with
        company SSO as the teammate.
        """,
        """
        On the teammate's machine, put a small PNG at ~/Pictures/headline.png whose only text is the
        headline BLUE HERON 27 in large letters, and a text file at ~/Documents/notes.txt with three
        short lines, the second reading "Bring the projector".
        """,
    ],
    known_issues="#29547 #34903",
    also={"persona": "new-user", "placement": "desktop-client"},
)
@agentic.machines("ubuntu-24.04-desktop", "laptop-linux")
@agentic.budget(minutes=30)
@agentic.variant(
    "large-file",
    change="""
        The teammate attaches a 30 MB PDF (any public, harmless document the operator stages at
        ~/Documents/large.pdf) instead of the text file. The upload either finishes through the
        relay with progress shown and the agent can read it, or is refused before it starts with a
        message that names the size limit; it never hangs, and the Crew's window stays usable while
        it uploads. Record the seconds the upload took.
    """,
)
def test_teams_relay_teammate_attachments(tester):
    """I attach a picture and a file to a chat in our Shared Crew, and everyone sees them

    As a teammate in our team's Crew, I want to attach a screenshot and a file to my chat from my
    own machine and have the agent on the host read them, so that I can share what I am looking at,
    and the owner sees the same picture I sent.
    """
    tester.play("""
        As the teammate, open your team's Crew and start a chat. Attach ~/Pictures/headline.png and
        ~/Documents/notes.txt with the composer's attach control, and send "What is the headline in
        the picture, and what does the second line of notes.txt say?"
    """)
    tester.play("Read your own sent message, then the reply.")
    tester.play("""
        As the owner, on the host, open the same chat and read the teammate's message and its
        attachments.
    """)
    tester.play("""
        As the teammate, reload the Crew's window (Ctrl+R), read your sent message again, and open
        the attached text file from the message.
    """)

    tester.check("""
        Both files upload through the relay within 10 s, with progress shown while they do, and the
        reply arrives within 60 s, quoting the headline and the line exactly: the agent on the host
        read both files.
    """)
    tester.check("""
        The teammate's own sent message shows the picture, not a broken-image chip or "Image failed
        to load", and still does after the reload.
    """)
    tester.check("""
        The owner sees the same picture and file on the teammate's message, under the teammate's
        name.
    """)
    tester.check("""
        Opening the attached text file from the message shows it to the teammate, or says plainly
        why it cannot, never a blank pane or a raw error.
    """)

    tester.look_for("""
        #29547: an image a guest attaches can show "Image failed to load" because the picture is
        read back from an owner-only file route; #34903: on the bundled KAS route a sent picture can
        show the same chip though the agent read it. Record which side shows it and for which file.
    """)
    tester.look_for("Where on the host the files were saved, if any page shows it.")
