"""Story knowledge-agent-search-and-graph, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Prepare a large folder kb-large (several hundred documents) and one very large document for
        the busy-ingest check.
        """,
        """
        Add at least two folder sources to the library before the graph step, and give the
        operator's graph address (the graph API URL with a depth parameter) to the tester.
        """,
        "For the bench step the gateway must be freshly started, with a real model backend.",
        """
        For the Bedrock variant, provide an AWS profile that can read one Bedrock Knowledge Base and
        its id, and a second profile with no access.
        """,
        """
        Before step 6, add the keys knowledge.auto_discover_folder and
        knowledge.auto_ingest_chunk_budget to the crew config file by hand.
        """,
        """
        Before step 7, re-save kirocrew-knowledge.json with a third-party tool (a JSON formatter
        that re-orders and re-indents the keys).
        """,
        """
        For step 8, provide a second dashboard user who is not the owner of this crew, signed in in
        another browser profile.
        """,
    ],
    known_issues="""
        #800 #2175 #2316 #2452 #3059 #3335 #4640 #4883 #5073 #5660 #6217 #9032 #9295 #9417 #9942
        #12157 #14344 #15626 #16823 #19869 #20065 #21414 #21763 #22301 #22838 #23361 #25155 #25402
        #26235 #26988 #30053
    """,
)
@linux_and_mac
@agentic.budget(minutes=80)
@agentic.variant(
    "bedrock-knowledge-base",
    change="""
        Install the bedrock extra, then add an Amazon Bedrock Knowledge Base source with the profile
        and the knowledge base id from the operator. Search for something that is in that knowledge
        base. Then break the profile (use the profile with no access) and search again, and sign in
        as a non-owner and try to add one. The knowledge base is queried live and nothing is
        ingested. Its hits merge into the search results and cite the original source_uri. The
        broken knowledge base fails open within 5 seconds, so the other results still appear. The
        row shows Live only while the grant holds. A non-owner add is refused, and an export of the
        library leaves the Bedrock source out.
    """,
    sign_in="any",
)
@agentic.variant(
    "on-battery",
    change="""
        Run the crew on a laptop that is unplugged and running on battery, with the battery
        behaviour set in the config. Watch the background sweeps. They must pause or slow down as
        the configuration says, and run normally again once the laptop is plugged in.
    """,
    machines=["laptop-linux"],
)
def test_knowledge_agent_search_and_graph(tester):
    """My agent adds to and searches the library while I keep working; tune the knowledge settings
    and keep them safe

    As someone who lets my agent keep its own notes in the library, I want its saved documents, its
    searches and the knowledge graph to work while a big ingest runs and while I chat, so that the
    library helps and never gets in the way. As someone who runs a crew on a shared or enterprise
    machine, I want the Knowledge settings to save and survive a restart, bad values and outside
    edits to be refused or repaired, and other people to be unable to read my library, so that the
    library stays correct and private.
    """
    tester.play("""
        Open a markdown file in the reader panel. Use the add-to-Knowledge control on it twice. Then
        use the same toggle to remove it.
    """)
    tester.play("""
        Ask the agent to save a document with its knowledge_add_document tool and a source_uri of
        https://example.com/guide. Then start a second add, stop the turn in the middle, and ask the
        agent to retry it.
    """)
    tester.play("""
        Ask the agent to save a document whose body contains CLI command text, for example a
        paragraph that explains how to run kirocrew restart.
    """)
    tester.play("""
        Start the ingest of kb-large and of the very large document. While it runs, chat with the
        agent, ask it with @knowledge to look something up, and ask it to run
        local_knowledge_search.
    """)
    tester.play("""
        In a terminal run kirocrew knowledge stats. Then ask the agent to search with a namespace,
        and again with a source_id taken from the stats.
    """)
    tester.play("""
        Open the knowledge graph. Choose one source, open a hub entity, and look for clusters. Then
        open the operator's graph address with depth 1, 2 and 3.
    """)
    tester.play("""
        Restart the gateway, wait for it to finish starting, and run kirocrew bench kb-retrieval at
        once.
    """)
    tester.play("""
        Open Customize → Knowledge → Settings. Change auto-add, auto-artifacts, the embed rate, the
        extraction model, the effort and the pool size. Click out of each field, then reload the
        page. Then open Settings → Chat and look for a Knowledge section.
    """)
    tester.play("""
        Turn artifact auto-ingest off. Ask the agent to make two artifacts in chat. Turn auto-ingest
        on again, restart the gateway, and open the library.
    """)
    tester.play("""
        In Sources, press Sync on the aggregate Artifacts source. Then press Sync on the aggregate
        Auto-added source.
    """)
    tester.play("""
        In the extraction model field, type a malformed value (spaces and symbols), then a name
        longer than 64 characters. Save each.
    """)
    tester.play("""
        Add a Web page source whose address is on a host that is not on the allowed list.
    """)
    tester.play("""
        Save the Knowledge settings once, then read the crew config file and look for
        knowledge.auto_discover_folder and knowledge.auto_ingest_chunk_budget.
    """)
    tester.play("""
        Add a small note to the library and watch the extraction run, after the third-party tool has
        rewritten kirocrew-knowledge.json.
    """)
    tester.play("""
        As the second dashboard user who is not the owner, try to open the Knowledge page, ingest a
        file and delete a source.
    """)

    tester.check("""
        The second add is refused as a duplicate (409). The toggle takes the file out of the
        knowledge library.
    """)
    tester.check("""
        The add works without a 403 and the document is stored once, even after the interrupted add
        and the retry. A search hit cites the source_uri and not an agent:// address.
    """)
    tester.check("A document that contains CLI command text is stored and is not refused.")
    tester.check("""
        There is no HTTP 500. The first search does not hang, and the dashboard stays live and
        answers while the big ingest runs.
    """)
    tester.check("""
        The stats show per-source counts. A namespace search and a source_id search return only
        results from that namespace or source.
    """)
    tester.check("""
        Only the chosen source is shown and the clusters render. The graph API answers at every
        depth from 1 to 3. The UI has no depth slider. No too many SQL variables error appears.
    """)
    tester.check("""
        The bench waits for the embedder to be ready, then reports recall@k, MRR, nDCG and MAP@k.
    """)
    tester.check("""
        Every value persists after the blur and after the reload. Settings → Chat has no Knowledge
        section, and there is no chunk-limit or max-sources field anywhere.
    """)
    tester.check("""
        The artifacts made while auto-ingest was off are reconciled into the library after the
        restart.
    """)
    tester.check("""
        Sync on the Artifacts source runs the reconcile and leaves no sticky error. Sync on the
        Auto-added source is refused.
    """)
    tester.check("""
        A malformed value and a value over 64 characters are both refused, and the previous model
        stays set.
    """)
    tester.check("The web page source is refused because its host is not allowed.")
    tester.check("Both retired keys are removed from the config file when the settings are saved.")
    tester.check("""
        Extraction keeps running. The knowledge template is repaired and the note is processed.
    """)
    tester.check("""
        The second user is refused for read, ingest and delete, and nothing changes in the library.
    """)

    tester.look_for("A hit that cites agent:// instead of the address the agent gave.")
    tester.look_for("A pause in the chat window while the ingest runs.")
    tester.look_for("A graph that shows entities from sources the user did not choose.")
    tester.look_for("A refused value that looks saved after a reload.")
    tester.look_for("A refusal that is only a blank screen, with no sentence to explain it.")
    tester.look_for("Any sticky red error on a source after a later sync worked.")
