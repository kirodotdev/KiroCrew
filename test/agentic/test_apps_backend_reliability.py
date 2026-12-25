"""Story apps-backend-reliability, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    known_issues="""
        #6682 #7680 #7978 #9015 #10649 #11772 #12759 #19163 #20732 #22668 #24264 #24700 #25364
        #25762
    """,
)
@linux_and_mac
@agentic.budget(minutes=35)
@agentic.variant(
    "windows-reserved-storage-keys",
    change="""
        On Windows, have an app save AppStorage keys CON and a:b, then read them back. Both save and
        read.
    """,
    machines=["windows-11"],
    known_issues="#12250",
)
def test_apps_backend_reliability(tester):
    """App backends recover from crashes, restarts and wiped data

    As someone who relies on apps day to day, I want a crashed or stuck app backend to restart, say
    clearly when it cannot, and never leave orphans, so that one bad app never takes the dashboard
    with it.
    """
    tester.play("Kill an enabled app's backend process.")
    tester.play("Crash an app twice and read its backend log; then write over 1 MiB to it.")
    tester.play("Make an app's backend fail to restart again and again.")
    tester.play("Call an app route that throws.")
    tester.play("Stop the gateway with app backends running, then start it.")
    tester.play("Wipe an app's data folder and open it.")
    tester.play("Start a long app job, navigate away and back; press Cancel and reload.")
    tester.play("In an app's chat embed, make the agent call ask_question.")
    tester.play("""
        Have an app post a notification and run a job that fails, without opening the app.
    """)
    tester.play("Switch quickly between two apps.")
    tester.play("Disable File Explorer and open it.")

    tester.check("The backend is restarted.")
    tester.check("The log keeps the earlier content and rotates at 1 MiB.")
    tester.check("A banner names the restart-exhausted state and says to toggle the app to retry.")
    tester.check("The route answers 502 JSON, with a WARNING log line and an audit row.")
    tester.check("No orphan backends are left after the restart.")
    tester.check("The app loads and is not stuck on Initializing.")
    tester.check('The job is still running on return, then shows "cancelling".')
    tester.check("The question card shows and is answered inside the embed.")
    tester.check("The rail badge shows before opening, and the job's state dot is right.")
    tester.check("The second app is shown.")
    tester.check("A health banner shows instead of an endless spinner.")

    tester.look_for("Gateway responsiveness while an app is crash-looping.")
