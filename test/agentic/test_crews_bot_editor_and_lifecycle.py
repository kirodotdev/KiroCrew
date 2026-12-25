"""Story crews-bot-editor-and-lifecycle, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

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
        Before the story, create a Bot named "Scout" with a custom agent "helper-a" in its skills,
        and give it two check-ins and an avatar. Make a second custom agent called "helper-b".
        """,
        """
        Prepare a `.crewmate` file with an agent, a skill, a hook and a schedule in it, a sound
        avatar pack (one short sound per state and one sound over the size limit), a Lottie avatar
        pack, a sprite avatar pack, and a Lottie file that refers to an image on a web address.
        """,
        "Prepare a Bot template with 40 skills attached.",
        """
        Before the story, make a Bot "Scout" and a Bot "Atlas". Give Atlas a running watch loop and
        a scheduled script job, and give it one skill from an app that adds a wildcard skill set.
        Put a fact only Atlas knows ("Atlas fact: the blue folder is for invoices") in its memory.
        """,
        """
        Before the story, copy a second dashboard access token that does not belong to the
        dashboard's owner (a viewer-level or other-user token) and keep it ready for the last step.
        """,
        'Make one custom agent template named "Reviewer" that is not a Bot.',
    ],
    known_issues="""
        #2768 #3301 #6106 #6989 #7443 #7576 #8307 #8324 #8494 #8960 #9936 #10087 #10108 #10223
        #11222 #11466 #13492 #17836 #19037 #21660 #21721 #22551 #22975 #23280 #23565 #23592 #24023
        #24686 #24740 #25091 #25994 #26000 #27720 #28480 #28501
    """,
)
@linux
@agentic.budget(minutes=95)
@agentic.variant(
    "rename-while-working",
    change="""
        Ask the Bot for a long job ("Count from 1 to 100 with a one-second sleep"), rename the Bot
        while it is working, and wait for it to finish. The run must finish and its result must show
        in the renamed Bot's chat and in the one activity log, with the slug unchanged.
    """,
)
@agentic.variant(
    "pinned-effort-on-cron",
    change="""
        Use a Bot on the Kiro CLI backend. Pin its reasoning effort to "high" in its profile, create
        a schedule that fires one minute from now, and when it fires open the session it started.
        The session must run at the pinned effort, not the default.
    """,
    preconditions={"kiro_cli": "signed-in"},
)
@agentic.variant(
    "edit-after-reload",
    change="""
        Repeat the edit of Scout's permission, model and effort, then reload the dashboard and
        restart the gateway. The values must still be there, and the next Scout reply must use them.
    """,
)
def test_crews_bot_editor_and_lifecycle(tester):
    """I rename, edit, give a face to, import and delete a Bot without losing track of its work; i
    shape a Bot from its profile card and its editor, and only the owner can change it

    As someone who looks after several Bots, I want renaming, editing, importing and deleting a Bot
    to keep its history, folders and settings consistent, so that nothing is lost or left behind. As
    a user who tunes a Bot to my work, I want its profile card and editor to save what I set, show
    what it can do and run its schedules, so that the Bot behaves the way I configured it and nobody
    else can change it.
    """
    tester.play("""
        Chat with "Scout" ("Say hello"). Rename the Bot to "Ranger" in its editor, chat again ("Say
        hello again"), then open the Bot's profile activity and the data folder's crew-log/members
        folder, and read the activity address /api/members/<slug>/activity with the dashboard token.
    """)
    tester.play("""
        Delete "Ranger". Create a new Bot named "Ranger" again. Look at the data folder's
        crew-log/members folder and at the Bot templates list.
    """)
    tester.play("""
        Create a Bot "Doomed" with a check-in, an avatar and a worktree, then delete it from a
        terminal with `kirocrew agent delete Doomed` and look at what is left.
    """)
    tester.play("""
        Ask "Ranger" in its own chat "Create three chats called Notes, Plans and Ideas, and two
        folders called Drafts and Archive, and put the chats in them." Then rename the Bot to
        "Pathfinder" and open the chat sidebar.
    """)
    tester.play("""
        In the editor for "Pathfinder", rename custom agent "helper-a" to "helper-c" in Customize →
        Agents, then come back to the Bot's skills list and press Remove on the entry that still
        says "helper-a".
    """)
    tester.play("""
        In "Pathfinder"'s abilities, add the custom agent "helper-b" after giving it a hook and a
        permission rule. Ask the Bot to start a worker and open the worker's chat.
    """)
    tester.play("Attach the 40-skill template to a Bot and save.")
    tester.play("""
        Open "Pathfinder" in two browser tabs. In Advanced → "Worker's extra kit", change and save
        one tab, then change and save the other tab without reloading.
    """)
    tester.play("""
        From the App Kit, import the `.crewmate` file. Read the owner card, approve it, and then ask
        the Bot's chat to import the same file itself.
    """)
    tester.play("""
        Edit "Pathfinder"'s avatar. Load the sound pack, then the Lottie pack, then the sprite pack,
        then the Lottie file with the remote image.
    """)
    tester.play("""
        On an older Bot with the ghost face, change its traits, then change its working, done and
        error faces, and send it a message that finishes and one that fails.
    """)
    tester.play("""
        Make a change in one pane of the Bot editor and leave without saving (press another Bot, or
        the Bots menu).
    """)
    tester.play("""
        Resize the window to 390 px wide and open the Bot editor. Open the Bot's profile, then
        Settings → Permissions, counting the taps.
    """)
    tester.play("Open the Crew Companion app, read the day counters, then press Turn off.")
    tester.play("""
        Open Scout from Bots and click the pill in its header to open the profile card. Set its
        permission mode, its model and its reasoning effort to values you can recognise, close the
        card and open it again, then send Scout a short message and read what the chat shows about
        the model and effort.
    """)
    tester.play("""
        On the profile card press Fresh start, then reload the browser and look under Scout's name.
    """)
    tester.play("Open Atlas's profile, then its Schedules tab and its Profile tab.")
    tester.play("Scroll to the abilities section of Atlas's profile and read it.")
    tester.play("""
        On Atlas's Schedules tab create a schedule that asks "What is the Atlas fact?" every day,
        five minutes from now. Open the job, then wait for it to run.
    """)
    tester.play("""
        Open the editor for Scout, change its description and save. Then in a terminal send a POST
        to the fork endpoint for Scout (the editor's network tab shows the address), and finally
        fork "Reviewer", look at the copy, and use Reset on it.
    """)
    tester.play("""
        Set a colour on "Reviewer" in its editor (look at the swatches offered), save, start a chat
        with it and look at its card.
    """)
    tester.play("""
        Open the editor for Scout, go to Schedules and press New schedule, read the form, type a
        name and then try to leave the editor without saving.
    """)
    tester.play("""
        Using the other access token, edit Scout's workspace settings and open Scout's chat thread
        through the dashboard's address.
    """)

    tester.check("""
        Renaming a Bot leaves its key (slug) unchanged. Its activity stays in one
        crew-log/members/<slug>-<digest>/ log, and /api/members/<slug>/activity lists the sessions
        from before and after the rename.
    """)
    tester.check("""
        Deleting a Bot and creating one with the same name is not blocked as "already in use"; the
        old crew log folder is reclaimed (the new Bot starts with an empty history) and the old
        Bot's template copy is gone from the templates list.
    """)
    tester.check("""
        `kirocrew agent delete` removes the Bot's check-ins, avatar, worktrees and private copy, and
        nothing of "Doomed" is left behind.
    """)
    tester.check("""
        Every chat and folder the Bot made is under one home folder named for the Bot, and renaming
        the Bot renames that folder along with it.
    """)
    tester.check("""
        Removing a skills entry whose agent was renamed drops the entry from the Bot's file, with no
        error and no copy of the old name kept.
    """)
    tester.check("""
        Adding an agent with hooks and permissions to a Bot's abilities is accepted, and a worker
        the Bot starts carries those hooks and permissions.
    """)
    tester.check("""
        A template with many skills is saved and used without a "too many resources" refusal.
    """)
    tester.check("""
        Saving with a stale revision of the Worker's extra kit gives a readable error in the
        dashboard's language (not raw JSON), the preview is grouped by kind, and "Built From" shows
        the merged kit.
    """)
    tester.check("""
        Importing a `.crewmate` shows an owner card listing every part of the file (agent, skill,
        hook, schedule), asks for normal approval, and a Bot's own agent cannot propose the import
        itself.
    """)
    tester.check("""
        A sound pack plays the sound for each state, and the over-size sound is skipped with a note;
        a Lottie or sprite pack animates; and a Lottie file that refers to a remote image is
        refused.
    """)
    tester.check("""
        Changing the traits or the working, done and error faces of a ghost-face Bot updates the
        avatar in each state.
    """)
    tester.check("""
        Leaving the Bot editor with an unsaved pane asks whether to discard the changes.
    """)
    tester.check("""
        On a 390 px window the editor's side rail becomes a select, and Permissions is reached in
        two taps from the Bot's profile settings.
    """)
    tester.check("""
        The Crew Companion app counts "tomorrow" or "N days" and "N days together" by calendar day,
        not by 24-hour blocks, and Turn off works.
    """)
    tester.check("""
        The permission mode, model and reasoning effort are still set after the card is closed and
        opened, and the next reply from Scout uses them (the chat shows the chosen model and
        effort).
    """)
    tester.check("""
        A "Fresh start" pill appears under Scout's name and is still there after the reload; the
        reset itself is still shown as done.
    """)
    tester.check("""
        Atlas's Schedules tab shows its watch row and its script schedule, with Heartbeat as the
        first row; the Profile tab shows no Monitor readout.
    """)
    tester.check("""
        The abilities section has a band that says what the Bot "comes with" and a band for what was
        "added", and the skills from the app's wildcard set are counted in it.
    """)
    tester.check("""
        The new job shows Atlas as its owner (the job's member_id is Atlas's key), and when it runs
        it answers with the Atlas fact, which only Atlas's memory holds.
    """)
    tester.check("""
        Scout is edited in place, with no "Customized" badge and no Reset button; the POST on Scout
        is refused with a 409 and the code cannot_fork_mate; forking "Reviewer" makes a private
        copy, the shared template is unchanged, and Reset on the copy points it back at the
        template.
    """)
    tester.check("""
        The "Reviewer" card shows the colour that was set, and the editor offers 8 colour swatches.
    """)
    tester.check("""
        New schedule opens an inline form inside the editor, with Scout already filled in as the
        Bot; leaving with unsaved edits asks whether to discard them.
    """)
    tester.check("""
        Both requests with the other token are refused with a 403, and nothing in Scout's workspace
        or thread changed.
    """)

    tester.look_for("Whether the old Bot's name shows up in the chat sidebar after a rename.")
    tester.look_for("Whether a deleted Bot's check-ins still fire after the delete.")
    tester.look_for("A setting that looks saved in the card but not in the next reply.")
    tester.look_for("The profile showing Monitor information that belongs on the Schedules tab.")
