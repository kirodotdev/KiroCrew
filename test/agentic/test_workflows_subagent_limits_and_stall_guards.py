"""Story workflows-subagent-limits-and-stall-guards, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux


@agentic.story(
    priority="P1",
    sign_in="idc",
    operator_steps=[
        """
        Before the story, sign Kiro Crew in with a working model backend, and give the user a small
        project folder at ~/projects/demo with a README and a few text files.
        """,
        "Be able to restart the gateway and to start a background load on the host.",
        """
        Be able to hold and release memory on the machine (for example with a stress tool), and to
        change settings in the dashboard.
        """,
    ],
    known_issues="""
        #124 #148 #364 #553 #2432 #3491 #4175 #8891 #13725 #13890 #15022 #16347 #17017 #17106 #17254
        #18633 #18910 #20503 #20801 #21126 #21636 #23914
    """,
    also={"persona": "admin"},
)
@linux
@agentic.budget(minutes=95)
@agentic.variant(
    "mac-heavy-load",
    change="""
        Run the story on a Mac that is already busy (16 GB or less, several large apps open and a
        long video export running). Ask for a sub-agent, then for 3. None may be refused for memory.
        If one is held, its row must say it is held for memory and why, and it must start once the
        load drops.
    """,
    machines=["macos-arm64"],
)
@agentic.variant(
    "linux-small-box",
    change="""
        Run the story on a small Linux server (4 GB RAM). The posture limits above the real RAM must
        not refuse, and under the memory floor the 3 sub-agents queue with the reason "held for
        memory".
    """,
    machines=["ubuntu-24.04-server"],
)
def test_workflows_subagent_limits_and_stall_guards(tester):
    """Sub-agent limits and long jobs: the cap, the stall guard and the timeout message; my busy
    laptop or small box is not falsely refused, and a held sub-agent says why

    As an admin who tunes how many sub-agents may run and how long they may work, I want the limits
    to be clamped and shown consistently, and long quiet jobs not to be killed, so that real work
    finishes and settings cannot break the host. As someone who runs Kiro Crew on a busy 16 GB
    machine or a small box, I want helper agents to start when there is room and to say plainly when
    they are held for memory, so that I am never refused for no reason and never left guessing.
    """
    tester.play("""
        Open Settings and set max_subagents to 0, then restart the gateway and read the cap shown in
        the header chip and in the Tasks & capacity card. Then set it to 9999 and restart again.
    """)
    tester.play("""
        Lower the cap while sub-agents run, and also put the host under load (a build in the
        background). Compare the header chip with the Tasks & capacity card, and read when the word
        "lowered" appears.
    """)
    tester.play("""
        Ask the chat for 60 sub-agents in a single call. Look at the header chip and use the
        dashboard while they run.
    """)
    tester.play("""
        Start a sub-agent that keeps working for more than 30 minutes and makes more than 200 tool
        calls (for example, ask it to read each file of a large folder one by one). Check on it
        after 35 minutes.
    """)
    tester.play("""
        Start a sub-agent that is told to answer a question using words only and to use no tools.
    """)
    tester.play("""
        Start one sub-agent that runs a slow command with no output for 4 minutes, and another that
        calls the wait tool with 270 seconds. Look at their status after 5 minutes.
    """)
    tester.play("""
        Start a sub-agent with a very tight turn limit so that it times out. Read the message on its
        card.
    """)
    tester.play("""
        Open Settings and set resource_pressure_gb and resource_critical_gb to values higher than
        the real RAM of this machine. Ask the chat for one sub-agent.
    """)
    tester.play("""
        Now lower the free memory below spawn_min_memory_gb: the operator starts a program that
        holds most of the free memory. Ask the chat for 3 sub-agents. Read each queued row and the
        chip.
    """)
    tester.play("""
        Free the memory again. Wait and check that the held sub-agents start by themselves.
    """)
    tester.play("""
        Open 4 chats in different slots and ask each one for a sub-agent, on a machine with plenty
        of free memory.
    """)
    tester.play("""
        On a tight machine, set agent.subagent_queue_max_wait_secs to 60. Hold most of the memory as
        in step 2 and ask for one sub-agent. Wait 90 seconds.
    """)
    tester.play("""
        Ask for 6 sub-agents on a machine that is already loaded (a build or a large test run in the
        background). Watch how they start.
    """)
    tester.play("""
        On a box that runs under a container memory limit (cgroup) where the usage file cannot be
        read (the operator makes it unreadable), ask for a sub-agent and read the queued chip.
    """)

    tester.check("""
        A max_subagents of 0 is sized automatically to at least 3. A value of 9999 is clamped to the
        allowed range when the settings load. Neither stops sub-agents from starting.
    """)
    tester.check("""
        The header chip and the Tasks & capacity card show the same cap. The word "lowered" shows
        only when the cap is below the value it had at start.
    """)
    tester.check("""
        With 60 sub-agents the chip groups them by wave, and the dashboard stays responsive: typing
        and switching chats do not lag.
    """)
    tester.check("""
        The sub-agent that works more than 30 minutes or makes more than 200 tool calls is not
        reaped. It is only stopped at 3 hours or 1000 turns.
    """)
    tester.check("""
        The completion of the sub-agent that used no tools carries the flag "no tool calls".
    """)
    tester.check("""
        Neither the slow silent command nor the long wait is flagged as stalled or reaped.
    """)
    tester.check("""
        The timeout message shows the real turn limit in the form "turn N/<cap>", not a fixed
        number.
    """)
    tester.check("""
        Setting the posture limits above the real RAM does not refuse the spawn: the sub-agent
        starts normally.
    """)
    tester.check("""
        Under the memory floor the spawns queue, and each queued row says it is held for memory.
        They do not fail with an error.
    """)
    tester.check("""
        When memory is free again the held sub-agents start by themselves and finish, without the
        user asking again.
    """)
    tester.check("""
        With free memory, the sub-agents of more than 2 chats run at the same time. They are not
        held to two chats.
    """)
    tester.check("""
        The memory-held sub-agent fails at about 60 seconds, and the message names the team member
        that never started and says it was memory.
    """)
    tester.check("""
        The 6 sub-agents start in waves, a few at a time. Every queued row shows its reason and the
        wait bound.
    """)
    tester.check("""
        The queued chip says "headroom unknown" with `cgroup_usage_unreadable`, and does not claim 0
        GB.
    """)

    tester.look_for("Whether changing max_subagents needs a restart and the dashboard says so.")
    tester.look_for("Whether the stall guard message tells the user how long it waited.")
    tester.look_for("""
        Whether the hold message gives a number the user can act on (how much memory is wanted and
        how much is free).
    """)
    tester.look_for("""
        Whether the Tasks & capacity card agrees with the chip on how many sub-agents may run.
    """)
