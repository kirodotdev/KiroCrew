"""Story memory-skills-load-and-pick, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="idc",
    known_issues="""
        #1790 #1866 #1926 #2465 #3194 #3433 #4067 #4323 #4736 #6276 #7003 #7648 #7857 #8259 #8434
        #11860 #12416 #14322 #14882 #15660 #17968 #20758 #21733 #21913 #22535 #22847 #23687
    """,
)
@linux_and_mac
@agentic.budget(minutes=75)
@agentic.variant(
    "sub-agent-return-turn",
    change="""
        Ask the agent to start a sub-agent for a short task, and wait for it to finish. The turn in
        which the sub-agent's result comes back to the parent chat must not auto-load any skill into
        the parent, even if the result text mentions a skill's name or trigger words.
    """,
    known_issues="#24574",
)
@agentic.variant(
    "read-only-skill-source",
    change="""
        Install the gateway so that one skills folder it reads lives on a read-only location (a
        read-only mount, or a Nix store path that cannot be written to). Start the gateway. It must
        start, list those skills, and report no write error; editing such a skill must say it is
        read-only.
    """,
    known_issues="#10457",
)
@agentic.variant(
    "custom-agent-on-kiro-cli",
    change="""
        Sign in to Kiro CLI version 2.7 or newer on the same machine, make a custom agent that uses
        the Kiro CLI engine, chat with it, and ask "Which skills can you see?" The reply must
        include the skills in the default skill folders of Kiro CLI (project and user), not an empty
        list.
    """,
    machines=["ubuntu-24.04-desktop"],
    preconditions={"kiro_cli": "signed-in"},
    known_issues="#20442",
)
@agentic.variant(
    "doctor-census",
    change="""
        On a host where the built-in apps have drifted from the shipped copy (change one built-in
        skill file by hand) and where there are many skill-view alias files, run `kirocrew doctor`.
        Its output must contain a line that names the drifted built-ins and a line that counts the
        alias files, and doctor must not report a failure for a normal setup.
    """,
    known_issues="#13293 #13282",
)
@agentic.variant(
    "non-owner-token",
    change="""
        Call `POST /api/skills` with a token that belongs to a non-owner member of the crew instead
        of the owner. The request must be refused with 403 and the refusal must show up as one row
        in the security event log; no skill is created.
    """,
    known_issues="#7393",
)
@agentic.variant(
    "github-rate-limit",
    change="""
        Run Discover from a network that GitHub already rate limits, then search Discover. The page
        must say that GitHub is rate limiting the search and when the limit resets, not "no results"
        or a bare error.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#21854",
)
@agentic.variant(
    "redirect-to-metadata-address",
    change="""
        Serve, from a local test web server, a skill link that redirects to the cloud metadata
        address 169.254.169.254, once written as plain digits and once in an alternative form (a
        decimal or hexadecimal address). Try to install from each. Both must be refused with a
        message that says the address is not allowed, and nothing is fetched from it.
    """,
)
def test_memory_skills_load_and_pick(tester):
    """My skills load fast, the right ones show up per project, and I can turn them on, off and call
    them by name; i write, edit and install skills from outside sources, and nothing unsafe or
    half-written gets in

    As someone with many skills across several projects, I want the agent to start quickly, to see
    only the skills that belong to the project I am in, and to let me add, disable and call skills
    by name, so that skills help me instead of slowing down or cluttering a chat. As someone who
    writes my own skills and installs others from GitHub, I want the skill editor and the installer
    to show me exactly what will be installed, keep what I wrote, and refuse names, files and links
    that could do harm, so that a skill is never a way around my machine's rules.
    """
    tester.play("""
        Before the story, install about 200 skills (a folder of small test skills), plus two
        projects: ~/projects/alpha with a .kiro/skills folder that holds a skill named
        alpha-checklist, and ~/projects/beta with a skill named beta-notes that is marked for the
        beta repository only. Restart the gateway the way the dashboard offers, open a chat and send
        "hi".
    """)
    tester.play("""
        Open a chat in ~/projects/alpha. Read the prompt that asks to trust the project's skills,
        accept it, then open the skills picker. Open a second chat in ~/projects/beta and open its
        picker. Then open a third chat in ~/projects/alpha-two (a different repository) and look for
        beta-notes.
    """)
    tester.play("""
        Open Settings → Skills, add the folder ~/extra-skills (it holds one skill, extra-lint) as an
        extra path, and save. Also put a symbolic link to a skill folder in your home folder and map
        that skill by its real (resolved) HOME path, then start a chat with an agent whose skills
        list is `skill://*`. Open the picker.
    """)
    tester.play("""
        Open the Apps page and disable one app that carries skills (a built-in or an installed app).
        Open the picker in a chat, the Skills page, and the command palette.
    """)
    tester.play("""
        In a chat send a few messages, then `/compact`, and then "Use $alpha-checklist on this
        repository." Send the skill name written exactly as in its file inside a sentence, and then
        the same word as a plain lower-case or capitalised word in prose that is not a skill name.
        Also try `$missing` (a name no skill has).
    """)
    tester.play("""
        Open the Skills page. Turn off skill injection, open Context budget, and read the ranked
        list of skills by cost. Turn it back on. Update the built-in apps the way the dashboard
        offers (or restart onto a newer build) and look at the switch again.
    """)
    tester.play("""
        Before the story, prepare a test GitHub repository (you need its owner/repo) with three
        skills: one whose description is a YAML block starting with `>` over several lines, one
        saved with Windows line endings whose description uses `|-`, and one that is plain. Open the
        dashboard and the Skills page.
    """)
    tester.play("""
        Open Discover and import `owner/repo@v1:skills/block-description` (a pinned reference to the
        first skill). Compare the preview with the installed skill's description in the Skills page.
        Do the same with the Windows line endings skill.
    """)
    tester.play("""
        Open a skill in the editor and break its frontmatter (remove the closing ---). Open a valid
        skill that has an extra field the editor does not know, change its description and save.
    """)
    tester.play("""
        Open a skill in the editor, then edit the same SKILL.md on disk in a terminal, then try to
        save from the editor.
    """)
    tester.play("""
        Create a user skill with the same name as a bundled skill, restart the gateway the way the
        dashboard offers, and list the skills.
    """)
    tester.play("""
        From a terminal call `POST /api/skills` with the name `.`, then with the name `/etc/x`, and
        call `GET` for the name `.` and the name `/etc/x`. Then PUT and DELETE a skill whose name
        starts with `kiro-user/`.
    """)
    tester.play("""
        Put a saved HTML web page, and a file saved in UTF-16, in as SKILL.md files in two skill
        folders. Open the Skills page.
    """)
    tester.play("""
        In Discover reinstall a skill that is already installed, with the skills folder made
        read-only for the moment of the write. Look at the old skill afterwards.
    """)

    tester.check("""
        The reply to "hi" arrives with no wait of several seconds for skill discovery, even with 200
        skills installed and a restart just done.
    """)
    tester.check("""
        The project's skills are offered only after a consent prompt; after consenting
        alpha-checklist is in the picker.
    """)
    tester.check("""
        The beta chat lists beta-notes and not alpha-checklist, the alpha chat lists the reverse,
        and the chat in the other repository never loads beta-notes.
    """)
    tester.check("""
        The extra folder is saved under the skills extra paths setting and extra-lint appears in the
        picker; the skill mapped by its resolved HOME path is listed too, and the flat-linked skills
        of an `skill://*` agent are included.
    """)
    tester.check("""
        After disabling the app, its skills stop matching, and they are gone from the picker, the
        Skills page and the command palette.
    """)
    tester.check("""
        A $alpha-checklist typed after /compact is found and its text is added to the message.
    """)
    tester.check("""
        Only a skill name written exactly (same case) fires it; the plain word in prose does not,
        and `$missing` shows a short "no such skill" notice and is never treated as a trigger.
    """)
    tester.check("""
        The Context budget shows the skills ranked by their cost, and the injection switch is still
        where you left it after the update.
    """)
    tester.check("""
        The preview and the installed skill both show the full description, many lines long, not
        only the first line or the characters `>` and `|-`.
    """)
    tester.check("""
        A skill with a broken frontmatter opens in the editor as raw text, so the user can fix it; a
        valid skill keeps its unknown fields after saving.
    """)
    tester.check("""
        Saving a skill after its file changed on disk is refused with a message that saving would
        undo the on-disk edit, and nothing is overwritten.
    """)
    tester.check("""
        A user skill named like a bundled one is still there after the restart; the restart does not
        delete it.
    """)
    tester.check("""
        A name that is rooted or a dot answers "404 not found"; POST with the name `.` answers 400
        `invalid_name`; `/etc/x` is saved as the skill `etc/x` inside the skills folder and nothing
        is written outside it; PUT and DELETE on a `kiro-user/` skill answer 405
        `readonly_skill_prefix`.
    """)
    tester.check("""
        The HTML page and the UTF-16 file are not listed as skills and are never injected into a
        chat.
    """)
    tester.check("""
        The pinned import installs exactly the named ref and path, and it can only be started by a
        person, not by an agent.
    """)
    tester.check("""
        When the write fails, the old version of the skill is still installed and usable, with an
        error that names the folder.
    """)

    tester.look_for("""
        Time to the first reply after a restart with 200 skills compared with 10 skills.
    """)
    tester.look_for("Whether the consent prompt says exactly which folder it is asking about.")
    tester.look_for("""
        Whether the extra path accepts a folder with a trailing slash or a ~ shortcut.
    """)
    tester.look_for("Whether the Discover preview says which commit the ref resolved to.")
    tester.look_for("Whether the editor's raw view says why the skill is broken.")
    tester.look_for("""
        Any skill file left half-written in the skills folder after the failed reinstall.
    """)
