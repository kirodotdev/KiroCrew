"""Story history-fork-export-import, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    known_issues="""
        #5325 #9685 #11607 #12196 #16614 #22684 #28848 #13102 #13110 #2513 #10288 #10617 #24386
        #16319
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=50)
@agentic.variant(
    "older-peer",
    change="""
        Send the chat to a peer that runs an older Kiro Crew release. The sender must stop with a
        plain "peer too old" message naming what to upgrade, and nothing is lost on the sender.
    """,
)
@agentic.variant(
    "export-large-chat",
    change="""
        Export a chat with more than 500 messages and several attached images. The export must
        finish, stay readable, and import back with the same number of messages.
    """,
)
def test_history_fork_export_import(tester):
    """Fork, export, import and send a chat to another crew

    As someone who moves work between crews and people, I want to fork, export, import and hand over
    a chat without losing context or leaking my machine details, so that others can continue where I
    stopped.
    """
    tester.play("""
        Open a new chat and send three messages. Schedule a one-minute cron into this same chat and
        wait for it to inject its message.
    """)
    tester.play("""
        Open the session menu and choose Export for import (JSON). Open the downloaded file in a
        text editor.
    """)
    tester.play("Import that file through the sessions import action.")
    tester.play("Open the session menu and choose Export as readable Markdown. Open the file.")
    tester.play("""
        Open the session menu and choose Copy session ID, then paste it into a text field. Choose
        Reference in chat and send the message.
    """)
    tester.play("""
        Open the session header menu, choose Initial prompt, then Copy prompt. Then choose Draft a
        new session from this prompt.
    """)
    tester.play("""
        Ask the agent to fork this chat (the session_fork tool). Archive a different chat, then ask
        the agent to revive it (the session_revive tool).
    """)
    tester.play("""
        With a second crew connected, use the session menu to send the chat to the other instance
        and continue it there. Repeat with a peer running an older release.
    """)
    tester.play("""
        On a crew with a connected remote crew, find one of the remote crew's chats in the Sessions
        list and click it.
    """)
    tester.play("""
        In that remote-bound chat, hover a message and look at its actions. Then turn remote crews
        off in Settings and look at the chat again.
    """)
    tester.play("Restore a snapshot of a chat from the snapshots list.")

    tester.check("""
        The cron message and every other message appears exactly once in both the JSON and Markdown
        export.
    """)
    tester.check("""
        The JSON file contains no host name, no login or account name and no home directory path.
    """)
    tester.check("""
        Importing creates a new chat under a group named "Imported" or "from <sender>" and the new
        chat stays open instead of jumping back to the old one.
    """)
    tester.check("""
        The Markdown file reads well in a plain editor, with each message once and each speaker
        named.
    """)
    tester.check("""
        The session key is on the clipboard and the reference to the chat is inserted in the message
        box.
    """)
    tester.check("""
        The first message of the chat is shown. The new session starts on the same agent, project
        and folder with the prompt in the composer and not sent.
    """)
    tester.check("The fork holds the copied transcript. The revived chat is back in the sidebar.")
    tester.check("""
        The other instance has the full context and the chat continues. The older peer is told in
        plain words that the peer is too old.
    """)
    tester.check("The remote crew's chat opens in the local pane with its transcript shown.")
    tester.check("""
        The remote-bound chat offers no continue, regenerate, edit or rewind. With remote crews off
        there is no remote-crews banner.
    """)
    tester.check("A warning says that the chat history is not carried with the restored snapshot.")

    tester.look_for("Any file name, user name, machine name or token inside an exported file.")
    tester.look_for("An imported chat that opens empty or with the roles swapped.")
