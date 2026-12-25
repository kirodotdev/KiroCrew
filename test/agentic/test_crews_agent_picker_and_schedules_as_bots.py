"""Story crews-agent-picker-and-schedules-as-bots, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, create a Bot "Scout" and a custom agent also named "Scout", and leave
        `dashboard.crewmates_in_agent_picker` off and `dashboard.crewmate_threads` on.
        """,
        """
        Prepare a small script job for the Schedule page that calls
        ScriptContext.crew_log_append("scheduled script ran") and is bound to the Bot "Scout" as its
        member.
        """,
        """
        Prepare an agent file in ~/.kiro/agents whose name is the number 42 (for example {"name":
        42, "prompt": "You answer briefly."}) and note its file name.
        """,
    ],
    known_issues="#14596 #23529 #24692 #16026 #21333 #19304 #21656 #13162 #12815 #1815",
)
@linux
@agentic.budget(minutes=40)
def test_crews_agent_picker_and_schedules_as_bots(tester):
    """I run scheduled jobs as a Bot and pick Bots and agents when I start a chat

    As someone who has both custom agents and Bots, I want the Schedule page and the chat agent
    picker to tell them apart and keep working when a file is odd or missing, so that a job or a
    chat runs as the one I picked.
    """
    tester.play("""
        Open Schedule and press New job. Look at the "Runs as" switch, flip it between Custom agent
        and Bot, and open the Agent dropdown in each position.
    """)
    tester.play("""
        Create a job that runs as the Bot "Scout" once a day. On disk, delete the Bot's agent file,
        then press Run now on the job and read the job's history.
    """)
    tester.play("""
        Put the prepared script job in place for "Scout" and run it. Open the Bot's page.
    """)
    tester.play("""
        In Settings, turn on `dashboard.crewmates_in_agent_picker`. Open a new chat and look at the
        agent picker.
    """)
    tester.play("""
        With the Bot "Scout" and the custom agent "Scout" both existing, open the agent picker again
        and read both entries.
    """)
    tester.play("""
        As the tester with the dashboard token, send a POST to /api/agents with approval_mode set to
        normal and open the thread it creates.
    """)
    tester.play("""
        Turn `dashboard.crewmate_threads` off and look at /api/chat/threads and the dashboard. Turn
        it on again and look without restarting the gateway.
    """)
    tester.play("""
        Put the agent file with the numeric name in ~/.kiro/agents, then open Customize → Agents.
    """)

    tester.check("""
        The New job form has a "Runs as" switch with Custom agent and Bot, and its Agent dropdown
        lists the templates in one plain list, without groups.
    """)
    tester.check("""
        Running the job after the Bot's agent file is deleted shows a visible `WorkerKitUnreadable`
        error in the job's history, not a silent skip or an endless run.
    """)
    tester.check("""
        The script job bound to the Bot appends its line through ScriptContext.crew_log_append, and
        the Bot's page shows the new line without a reload.
    """)
    tester.check("""
        With `dashboard.crewmates_in_agent_picker` on, the Bots are listed in the chat agent picker.
    """)
    tester.check("""
        A Bot and a custom agent with the same name are both shown in the picker, labelled with
        their own memory or shared memory, and the Bot is kept (not hidden by the agent).
    """)
    tester.check("""
        A thread created by POST /api/agents with approval_mode normal opens in normal approval
        mode, and asks before a tool that needs approval.
    """)
    tester.check("""
        With `dashboard.crewmate_threads` off, /api/chat/threads and the paths below it answer 404
        and no Bot-thread UI is shown; with it on again it appears without restarting the gateway.
    """)
    tester.check("""
        An agent file with a numeric name does not stop Customize → Agents from loading, and the
        other agents are still listed.
    """)

    tester.look_for("""
        Whether the picker shows the Bot's name twice when the same name is both a Bot and an agent.
    """)
    tester.look_for("Whether the job's error text names the file that could not be read.")
