"""Story channels-discord-everyday, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=["Use the Discord test server, its test bot and two Discord test accounts."],
    known_issues="#830 #1052 #1053 #2326 #3501 #3686 #5153 #14117 #15305 #18268 #21776",
    also={"persona": "new-user"},
)
@agentic.machines("ubuntu-24.04-desktop", "windows-11")
@agentic.budget(minutes=40)
def test_channels_discord_everyday(tester):
    """Use the agent day to day from Discord

    As someone whose team lives in Discord, I want the bot's commands, threads and sessions to work
    and to keep my conversation, so that Discord is a full way to work with my crew.
    """
    tester.play("""
        Connect the Discord test bot and connect a session to Discord; reply to one of the bot's
        messages.
    """)
    tester.play("Type / and read the menu; then send about ten commands quickly.")
    tester.play("Send a message while the bound DM is busy.")
    tester.play("""
        Type !sessions, then !sessions <a word from a session title>; resume one and attach a file.
    """)
    tester.play("Use /agent, then /agent <name>.")
    tester.play("""
        Turn on auto_thread for one channel: post there, restart the gateway, post in the bot's
        thread, then remove the channel id and post again.
    """)
    tester.play("""
        Open the menu of a Discord-mirrored session in the dashboard; then drop the binding (remove
        the bot from the channel) and resume.
    """)

    tester.check("Replying to a bot message continues the same session.")
    tester.check("""
        The / menu has 10 commands (new, compact, model, agent, status, sessions, link, unlink,
        stop, help); fast commands are rate limited and a 429 is retried after retry_after.
    """)
    tester.check("The busy-time message is queued and then answered.")
    tester.check("""
        !sessions lists 10 recent sessions, filters by words, replays the last 5 on resume, and the
        file reaches the agent.
    """)
    tester.check("/agent lists agents and /agent <name> switches.")
    tester.check("""
        The reply goes to a new thread; the thread is still answered after restart; the removed
        channel is refused.
    """)
    tester.check("""
        The menu offers Unlink, a paused mirror is labelled, and the channel is told when the
        binding is lost.
    """)

    tester.look_for("Discord rate-limit errors shown to the user.")
