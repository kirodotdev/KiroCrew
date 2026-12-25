"""Story apps-builtin-everyday-apps, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        "For the org-chart and code-host rows, use disposable accounts on those services.",
    ],
    known_issues="""
        #1077 #1122 #1316 #2470 #2996 #2997 #3077 #3294 #4090 #4171 #4440 #10272 #10551 #10685
        #11392 #20969 #21476 #21654 #22289 #22456 #23061 #24689 #24973 #26061 #26111 #26264
    """,
)
@linux_and_mac
@agentic.budget(minutes=45)
@agentic.variant(
    "files-on-macos",
    change="""
        On macOS open the Files app. It opens at the home folder with no privacy (TCC) prompts.
    """,
    machines=["macos-arm64"],
    known_issues="#1389",
)
@agentic.variant(
    "desktop-mochi-tools",
    change="""
        In the desktop app, ask the Mochi pet to spawn a subagent, save a lesson and add a schedule.
        spawn_run, learn_add and cron_add all work.
    """,
    machines=["macos-arm64"],
    known_issues="#6888",
)
@agentic.variant(
    "windows-companion-drag",
    change="""
        In the Windows desktop app, drag the Crew Companion overlay around and click it. Drag and
        clicks both work.
    """,
    machines=["windows-11"],
    known_issues="#16597",
)
def test_apps_builtin_everyday_apps(tester):
    """Everyday built-in apps (Notes, Files, Papyrus, Mochi and friends) work and stay safe

    As someone using the apps that come with Kiro Crew, I want Notes, Files, Papyrus, Mochi and the
    other built-ins to keep my work, render it well and refuse unsafe actions, so that I can use
    them daily without surprises.
    """
    tester.play("In Notes save a note, restart the gateway, and open it again.")
    tester.play("""
        In Notes collapse a folder, leave and return; render a table, a mermaid diagram, an image, a
        ```python block and an invalid mermaid block.
    """)
    tester.play("Turn on Notes auto-sync, close the tab, and wait 5 minutes.")
    tester.play("""
        Add a #中文 tag, name a note CON, open a vault at <clone_root>-old/x, and toggle full width.
    """)
    tester.play("""
        Open the Files tab in a repo with a submodule; create a folder on disk and press Refresh.
    """)
    tester.play(r"In Papyrus try \write18 and a write to .git/config.")
    tester.play("""
        In Mochi unpin something with the disk full; send a chat image whose path is missing.
    """)
    tester.play("Press pptx-maker's Vibe button.")
    tester.play("Ask Personal Shopper for something you need.")
    tester.play("In Design Tweak right-click an element in the preview.")
    tester.play("Run Scaffolder create on an already set-up project.")
    tester.play("In the org chart switch Open / Closed / All; open WakaTime Today.")
    tester.play("""
        Add a Gerrit host in dashboard.gerrit_hosts and paste a change link; add 2 Bitbucket Server
        hosts without a token; paste a GitLab /-/work_items/5 link in chat.
    """)

    tester.check("The note is still there after the restart.")
    tester.check("""
        The folder is still collapsed; everything renders; the invalid mermaid shows its source.
    """)
    tester.check("Notes keeps syncing with the tab closed.")
    tester.check("""
        The tag is registered, CON is refused, the vault badge reads Local, and the column widens.
    """)
    tester.check("The submodule expands as a folder and the new folder appears.")
    tester.check(r"\write18 is not run and the .git/config write is refused.")
    tester.check("An error notice (pins_write_failed) shows, and the image row shows its path.")
    tester.check("A chat opens on the pptx-maker-vibe agent.")
    tester.check("It asks about the need first and never buys anything.")
    tester.check("The request lands in the project chat.")
    tester.check('Rows show "Already set up".')
    tester.check("Counts filter by state and WakaTime stats show.")
    tester.check("""
        The Changes panel shows the Gerrit change; a copyable secret name is offered for Bitbucket;
        the GitLab link becomes an issue chip.
    """)

    tester.look_for("Any built-in that writes outside its own folder.")
