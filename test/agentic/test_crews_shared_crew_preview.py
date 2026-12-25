"""Story crews-shared-crew-preview, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P2",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, prepare a second machine (or a second user profile with its own browser)
        with its own Kiro Crew signed in with a different test account, to play the teammate.
        """,
        """
        Check that the config key `dashboard.shared_crew` is on and that the environment variable
        KIROCREW_SHARED_CREW_PREVIEW is not set when the gateway starts.
        """,
    ],
    known_issues="#25620 #26913 #25640",
)
@linux
@agentic.budget(minutes=40)
@agentic.variant(
    "env-var-instead-of-card",
    change="""
        Leave the Shared Crew preview card off, set KIROCREW_SHARED_CREW_PREVIEW=1 in the
        environment the gateway is started from, and restart it. The Shared Crew features must be
        enabled just as if the card were on (the connect card in People appears); with the variable
        unset again and a restart, they are gone again.
    """,
)
def test_crews_shared_crew_preview(tester):
    """I share my crew with a teammate through the Shared Crew preview

    As the owner of a crew who wants a teammate to work in it with me, I want the Shared Crew
    preview to stay off until I turn it on, and then to guide me through connecting and inviting, so
    that a shared chat shows who is typing and who wrote what.
    """
    tester.play("""
        With `dashboard.shared_crew` on, the Shared Crew card in Settings → Developer → Feature
        previews off, and no KIROCREW_SHARED_CREW_PREVIEW=1 in the gateway's environment, open
        People, Settings and a chat, and look for anything about sharing a crew.
    """)
    tester.play("""
        Turn the Shared Crew card on and restart the gateway when it asks. Open the same places
        again.
    """)
    tester.play("""
        Open People. Read the connect card, do its two steps, and send an invite to the teammate's
        account. On the second machine, accept the invite.
    """)
    tester.play("""
        Read how People names the crew's owner on the teammate's side. Open one chat both of you can
        see, and have both people type into it at the same time, then each send a message.
    """)

    tester.check("""
        With `dashboard.shared_crew` on but the Shared Crew preview card off and no
        KIROCREW_SHARED_CREW_PREVIEW=1, nothing about sharing appears and nothing behaves
        differently from before.
    """)
    tester.check("""
        Turning the Shared Crew preview card on and restarting enables the feature; People now shows
        the two-step connect card and the invite.
    """)
    tester.check("""
        The owner is named by the machine the crew runs on, in words the teammate can tell apart
        from their own machine, not by an internal id.
    """)
    tester.check("""
        While one person is typing, the other sees that the first person has the turn (typing
        takeover), and each message in the shared chat carries a byline with the name of the person
        who sent it.
    """)

    tester.look_for("""
        Whether the card in Feature previews says a restart is needed before the user flips it.
    """)
    tester.look_for("Whether the invite can be sent to the same account that owns the crew.")
