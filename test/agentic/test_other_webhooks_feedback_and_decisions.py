"""Story other-webhooks-feedback-and-decisions, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Provide a disposable test repository on a public Git host with a few custom issue labels
        (not the stock ones), and point the dashboard feedback destination at it. Never use a real
        project tracker.
        """,
        """
        Prepare a second, fresh data home (a new user with no sessions) and a driver script that can
        complete a one-line chat turn in a new session on demand, so the tester can reach 10
        completed turns across 10 sessions quickly.
        """,
        """
        Give the tester a way to compute an HMAC-SHA256 signature of a request body with a shared
        secret (for example `openssl dgst -sha256 -hmac "<HOOK_SECRET_A>"`). Use only placeholder
        secrets and example.com addresses in payloads.
        """,
        """
        Make sure the test project has at least two skills with distinct trigger words and that the
        test profile can run a scheduled job and a subagent.
        """,
    ],
    known_issues="""
        #819 #2077 #2343 #4742 #5020 #26452 #30917 #1847 #628 #22558 #4341 #4763 #11490 #11495
        #11993 #11877
    """,
)
@linux
@agentic.budget(minutes=60)
@agentic.variant(
    "prerelease-report-chip",
    change="""
        Run this story's feedback step on a prerelease build (an insider or beta build installed
        next to the stable one, with its own data home). The "Report..." chip must be shown, and
        what it files or opens must be tagged with the build's channel (for example insider or beta)
        as Settings -> About names it.
    """,
    known_issues="#1996",
)
@agentic.variant(
    "local-decisions-narrowing",
    change="""
        The operator sets `capabilities.decisions` to disallow Decisions in the config of the data
        home, then the tester tries to set a local Decisions preset in Settings -> Decisions. The
        change must be refused with a message that names `decisions_local` as only able to narrow
        what the capability allows, and Decisions must stay off.
    """,
    known_issues="#16056",
)
@agentic.variant(
    "decisions-sagemaker-endpoint",
    change="""
        The operator has a disposable SageMaker endpoint (it bills by the hour, so delete it
        afterwards) in a test AWS account and a test profile that may call it. In Settings ->
        Decisions pick that endpoint as the decision model, then send a reply that has an image
        attached, once with image sharing not consented and once after consenting. Decisions must be
        answered by the endpoint (the operator sees the invocation in the endpoint's own log), and
        the image must reach the endpoint only after the consent.
    """,
    known_issues="#26917 #30747 #29478",
)
@agentic.variant(
    "incident-io-signals",
    change="""
        The operator has a disposable incident.io test account with a placeholder API key
        (`<INCIDENT_IO_KEY>`) and can raise and resolve a test alert. In Ops mission control add the
        incident.io provider with that key, raise an alert, then resolve it. The alert must appear
        as a signal in mission control, and the signal must clear once the alert is resolved.
    """,
    known_issues="#4951",
)
@agentic.variant(
    "ai-review-override-reason",
    change="""
        As a contributor on a test pull request in your own fork, where the AI review runs, comment
        `/ai-review override` with no class and a reason shorter than 20 characters (for example
        "ok"): it must be refused with a message about the 20-character minimum. Then comment
        `/ai-review override` with no class and a reason of 20 or more characters: before 2026-12-09
        it must be accepted with a warning and recorded as class `legacy`; on a run dated on or
        after 2026-12-09 it must be refused.
    """,
    known_issues="#22698",
)
def test_other_webhooks_feedback_and_decisions(tester):
    """Webhooks, feedback and survey prompts, and Decisions: signed calls wake my agent, feedback
    goes to the right tracker, Decisions picks skills

    As someone who connects outside systems to my crew and helps improve it, I want signed webhook
    calls to wake the agent I chose, feedback and survey prompts to behave, and Decisions to pick
    skills I can rate, so that my crew reacts to alerts on its own and I can tell the team what
    works without leaving the dashboard.
    """
    tester.play("""
        Open Settings, turn the Feature Preview on, and enable the Webhooks and Decisions previews.
        In Settings -> Webhooks create two named tokens, `source-a` and `source-b`. Copy each token
        value and its signing secret into a scratch file, because they are shown once.
    """)
    tester.play("""
        In the Webhooks settings route `source-a` to an agent you choose (not your default agent).
        Then open the Bot editor for a test Bot, open its Webhook pane, and bind `source-b` to that
        Bot.
    """)
    tester.play("""
        From a terminal, send a signed POST to `http://localhost:5476/api/hooks/agent` with
        `Authorization: Bearer <TOKEN_A>`, the signature header the Webhooks page documents, and the
        body `{"message":"Summarize this alert","source":"https://example.com/alerts/1"}`. Write
        down the session key in the response. Send the same call with the `source-b` token and write
        down its key.
    """)
    tester.play("""
        Poll the result: `GET /api/hooks/agent/status?sessionKey=<KEY_A>` with the `source-a`
        bearer. Then ask for `<KEY_B>` with the `source-a` bearer. Then ask for `<KEY_A>` with no
        Authorization header.
    """)
    tester.play("""
        In the Webhooks settings turn the kill switch on and repeat the signed POST from step 3 with
        the `source-a` token. Then send `PUT /api/hooks/<HOOK_ID>` (use the id of the `source-a`
        hook) with a small JSON body and no token. Turn the kill switch off and repeat the POST once
        more.
    """)
    tester.play("""
        Click "Request a Feature" in the dashboard, write a two-line test request, and file it. Note
        whether anything asks you to approve a command before the form opens. Open the filed issue
        in the test repository, read its labels, and click the tracker link the dashboard shows.
    """)
    tester.play("""
        Switch to the fresh data home with one or two sessions. Open the home screen and the chat
        sidebar and look for a survey row.
    """)
    tester.play("""
        In that fresh data home, turn telemetry on in Settings, then complete 10 turns across 10
        sessions with the driver script. Reload the dashboard and look for the survey row. Submit it
        and look again. On a second fresh data home that reached the same counts, dismiss the survey
        instead and look again.
    """)
    tester.play("""
        In a third fresh data home with 10 completed turns across 10 sessions, turn telemetry off in
        Settings, reload, and look for the survey row.
    """)
    tester.play("""
        Back in the main profile, open Settings -> Decisions and turn `decisions.enabled` on. In a
        project with two skills, start a chat and send a message that matches only one skill's
        trigger words. Open the reply's skill details, then rate the pick as the chat owner.
    """)
    tester.play("""
        Turn Decisions off, start a new chat in the same project, and send the same message. Compare
        which skills were loaded.
    """)
    tester.play("""
        Start a scheduled job that runs every minute and ask the agent to run a subagent that sleeps
        for 2 minutes. While both run, open Agent Worlds.
    """)

    tester.check("""
        The signed POST with the `source-a` token wakes the agent chosen for it and a session shows
        the posted text. The `source-b` call is handled by the Bot it is bound to, not by the agent
        routed from `source-a`.
    """)
    tester.check("""
        The status call with the same source's bearer returns the outcome, the start and end times
        and any MCP servers that were missing. A key that belongs to another source, and a key that
        does not exist, both return 404. The call with no token is refused and returns no run data.
    """)
    tester.check("""
        With the kill switch on, the signed POST returns 503 and no session starts. `PUT
        /api/hooks/<HOOK_ID>` without a token returns 403 and changes nothing. With the kill switch
        off, the POST wakes the agent again.
    """)
    tester.check("""
        Nothing asks for an approval before "Request a Feature" opens. The filed issue uses labels
        that exist in the test repository right now, not a stale built-in list, and the tracker link
        opens the tracker that belongs to this edition of Kiro Crew.
    """)
    tester.check("""
        A new user with few sessions sees no survey. After 10 completed turns and 10 sessions with
        telemetry permitted, a survey row appears. Submitting or dismissing it removes the row and
        it does not come back on reload. With telemetry off, the survey row never appears.
    """)
    tester.check("""
        With Decisions on, Jev picks the skill for the reply and the reply shows which one. The
        owner can rate the pick and the rating is kept after a reload. With Decisions off, skills
        load from their triggers as before.
    """)
    tester.check("""
        Agent Worlds shows the running scheduled job and the running subagent while they run.
    """)

    tester.look_for("""
        Whether a signing secret, token or full Authorization header shows up in the dashboard, its
        logs or a session transcript.
    """)
    tester.look_for("""
        Whether the status call distinguishes "another source's key" from "no such key", and whether
        either reveals that the other exists.
    """)
    tester.look_for("""
        How many clicks "Request a Feature" takes to a filed issue, and whether the dashboard ever
        shows an approval prompt for it.
    """)
    tester.look_for("""
        Whether the survey row shows up for a single person more than once per threshold, or after
        telemetry is turned off mid-session.
    """)
