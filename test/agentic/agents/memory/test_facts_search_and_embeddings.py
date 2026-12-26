"""Story memory-facts-search-and-embeddings, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P0",
    sign_in="idc",
    known_issues="#944 #2196 #961 #1149 #5755 #15127 #6460 #10391 #4139 #2833 #26269",
    also={"persona": "new-user"},
)
@linux_and_mac
@agentic.budget(minutes=40)
@agentic.variant(
    "old-markdown-memory",
    change="""
        Before the story, install the previous stable release and let it build up memory in the old
        markdown files (preferences, facts) without any embeddings. Update to the current release
        the way Kiro Crew offers. On the first start, the old memory must move to the new embeddings
        by itself at boot, with no "Migrate" button, and the facts must be found by search straight
        away with all the old entries still present.
    """,
    known_issues="#169",
)
@agentic.variant(
    "mean-pooling-model",
    change="""
        Apply a GGUF embedding model that uses mean pooling, in the Memory tab. After the re-embed,
        search for the deploy-day fact with a differently worded question; the right fact must be
        ranked first, not buried below unrelated facts.
    """,
    known_issues="#20395",
)
@agentic.variant(
    "idle-unload-and-reload",
    change="""
        Boot the gateway with the embedding model file already present, and note the gateway
        process's memory use. Leave the gateway idle for more than 60 minutes and note it again,
        then run a memory search and note it a third time. The model must be loaded at boot, memory
        use must fall by about the model's size after 60 minutes idle, and the search must work and
        bring it back up.
    """,
    known_issues="#19562",
)
@agentic.variant(
    "weights-not-repacked",
    change="""
        In Settings set `memory.embedding_weight_repack` to false, restart, and note the gateway's
        memory use before and after a first memory search. Memory use must be lower, by about the
        size of the repacked copy (about 446 MiB), than with the switch on, and search must still
        find the deploy-day fact.
    """,
    known_issues="#26355",
)
def test_memory_facts_search_and_embeddings(tester):
    """I tell the agent a fact, then find it again by searching, with memory that works out of the
    box and on my own files

    As a new user who has not installed any model server, I want the facts my agent remembers to be
    searchable straight away, including in Chinese and from files I edit by hand, and I want to
    change the search model without a restart, so that memory just works and stays under my control.
    """
    tester.play("""
        Before the story, use a machine with Kiro Crew signed in and no Ollama or other model server
        installed (check that `ollama` is not on the path). Open the dashboard, start a chat, and
        send "Remember that my deploy day is Thursday." Then open Memory and search for "when do I
        deploy". Read which embedding model the Memory tab shows.
    """)
    tester.play("""
        In a terminal, open the preferences.md file in your Kiro Crew memory folder in a text
        editor, add a line with a word that is not in any other memory (for example
        "zanzibarwidget"), save it, and run `kirocrew memory search zanzibarwidget`. Then run
        `kirocrew memory show` and `kirocrew memory stats`.
    """)
    tester.play("""
        In the Memory tab pick a different embedding model file (any other GGUF embedding model), or
        set `memory.embed_model_path` in Settings to its path. Watch the page until it settles. Then
        search for "when do I deploy" again.
    """)
    tester.play("""
        In the Memory tab delete the fact about the deploy day. Start a new chat, say "My deploy day
        is Thursday, please keep that in mind" and finish the chat. Reopen the facts list after the
        session ends.
    """)
    tester.play("""
        Search the episodic memory (the conversation history search) for a two-character Chinese
        word that you used in a past chat, for example "部署", with the embedding model turned off or
        not loaded.
    """)
    tester.play("""
        Tell the agent a fact written in Chinese that is just under the size limit for one memory
        entry (prepare a Chinese text file sized just under it, and paste its content), and read the
        reply.
    """)
    tester.play("""
        In a terminal call `GET /api/memory/semantic?limit=-1` and then `GET
        /api/memory/semantic?limit=0` with the dashboard's token and read the two answers.
    """)

    tester.check("""
        The fact is found by a differently worded search without any external model server; the
        Memory tab names the built-in model (Qwen3-Embedding-0.6B, 1024 dimensions) and says nothing
        about installing Ollama.
    """)
    tester.check("""
        A word added by hand to preferences.md is found by `kirocrew memory search` without a
        restart or a manual re-index.
    """)
    tester.check("""
        `kirocrew memory show` prints the stored memory as plain markdown, and `kirocrew memory
        stats` prints correct counts even though FAISS is not installed, with no traceback.
    """)
    tester.check("""
        Changing the model shows re-embedding progress and the new model's name, needs no gateway
        restart, and the earlier search still finds the fact afterwards.
    """)
    tester.check("""
        A fact deleted in the Memory tab stays deleted after the same fact is said again and the
        session is consolidated.
    """)
    tester.check("""
        The two-character Chinese word finds the matching past message, with no embeddings loaded.
    """)
    tester.check("""
        The long Chinese fact is accepted: it is not refused as too large, because the size check
        counts characters, not three times the characters.
    """)
    tester.check("""
        A negative limit returns one page of results, and a limit of 0 returns exactly one row;
        neither is an error or an empty list.
    """)

    tester.look_for("""
        Time from the first search to its answer on a machine that has never searched before (the
        model loads at boot, not on the first search).
    """)
    tester.look_for("Whether any screen mentions Ollama as a requirement.")
    tester.look_for("Disk space the built-in model uses, as the Memory tab reports it.")
