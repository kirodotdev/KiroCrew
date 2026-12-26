"""Story knowledge-file-formats-and-search, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from ...presets import linux_mac_and_windows


@agentic.story(
    priority="P1",
    sign_in="builder_id",
    operator_steps=[
        """
        Prepare a folder kb-formats with a .jsonl, an .org, a .ps1, a .php, a .pptx, an .adoc with
        nested relative include:: lines (the included files hold phrases found nowhere else), a
        .docx with a table and content controls, a note that has a Chinese sentence, and a Japanese
        document of about 48,000 characters with a distinctive phrase near the end.
        """,
        """
        Prepare a .docx that carries an XML external entity pointing at a local file such as
        /etc/hostname (a hostile test file).
        """,
        """
        Prepare a folder tree with ax/xb and abc/def.md plus a .kiroignore holding the single line
        a**b.
        """,
        """
        For the type-filter check, ingest a large folder first (a few thousand small files) so the
        library is big.
        """,
        "Create one folder source through the API with chunk_size set to the text abc.",
        """
        Give the a**b folder source a set of ignore_patterns that mixes upper and lower case names,
        so that a Windows and a Linux scan can be compared.
        """,
    ],
    known_issues="""
        #14405 #14616 #14424 #7647 #24543 #3000 #1910 #4978 #3558 #18324 #14876 #21778 #384 #6123
        #5894 #26251
    """,
)
@linux_mac_and_windows
@agentic.budget(minutes=45)
@agentic.variant(
    "windows-pdf-and-ignore-patterns",
    change="""
        On a Windows gateway that runs in a Python virtual environment, attach and ingest a PDF. Its
        text must be extracted and a phrase from it found by search. Then scan the same folder with
        the same ignore_patterns as on Linux and compare the file list with the one written down on
        Linux. The file set must be identical and the patterns must stay case-sensitive.
    """,
    machines=["windows-11"],
)
def test_knowledge_file_formats_and_search(tester):
    """Add files of many formats and find words inside them

    As someone whose documents come as Word, AsciiDoc, PDF and plain text in several languages, I
    want every supported format read and searchable, so that a phrase I remember is found whatever
    file it sits in, and a hostile file cannot read my disk.
    """
    tester.play("""
        Open Customize → Knowledge and read the list of supported formats in the add area. Then open
        the file picker and note which file types it accepts.
    """)
    tester.play("""
        Add the folder kb-formats and wait for it to settle. Open its file list and search for a
        phrase from each of the .jsonl, .org, .ps1 and .php files.
    """)
    tester.play("""
        Look at the .pptx in the file list. Then upload the same .pptx with the file upload and read
        the result.
    """)
    tester.play("""
        Upload the .adoc file and the .docx with the table. Search for a value inside a table cell,
        and for a phrase in the .adoc.
    """)
    tester.play("""
        Open the .adoc that includes other files and search for a phrase that exists only in an
        included file.
    """)
    tester.play("""
        Sync a local file source and search for a phrase that appears only in the body of a chunk,
        not in the file name or the first line.
    """)
    tester.play("Search for a single Chinese word that sits inside a longer sentence.")
    tester.play("Search for a phrase from near the end of the 48,000-character Japanese document.")
    tester.play("""
        Upload the hostile .docx. Search for the text of the local file it points at, and read the
        file's status.
    """)
    tester.play("""
        Open the source created with chunk_size abc and read its status and its file list.
    """)
    tester.play("""
        On the big library, search with a Type filter, then with a Status filter, then with a
        Namespace filter.
    """)
    tester.play("""
        Add the folder that holds the .kiroignore with a**b, with ignore_patterns set as the
        operator gave. Open the file list and look for ax/xb and abc/def.md. Write down the exact
        list of files the scan indexed, to compare with Windows.
    """)

    tester.check("The formats are listed once and the list matches what the file picker accepts.")
    tester.check("""
        The .jsonl, .org, .ps1 and .php files are all indexed and their phrases are found.
    """)
    tester.check("""
        A .pptx is not supported on a stock install. The upload ends with an error that says PPTX
        support requires python-pptx, and the folder scan skips the file.
    """)
    tester.check("Both the .adoc and the .docx are found, including the value in the table cell.")
    tester.check("""
        The included content is expanded and the phrase from the included file is found.
    """)
    tester.check("The sync succeeds and the body-only phrase is found.")
    tester.check("""
        The Chinese word is found even though no space separates it from the rest of the sentence.
    """)
    tester.check("The phrase near the end of the long Japanese document is found.")
    tester.check("""
        The hostile .docx cannot read local files. The local file's text is not in the library and a
        search for it finds nothing.
    """)
    tester.check("The source still ingests, using the default chunk size.")
    tester.check("Each filter returns real results and never a false 0.")
    tester.check("""
        ax/xb is not ignored by a**b and is indexed. abc/def.md is not ignored either, because a**b
        is not the same as a**.
    """)
    tester.check("""
        The ignore_patterns scan gives the same set of files on Windows as on Linux, and the
        patterns stay case-sensitive on both.
    """)

    tester.look_for("""
        A format that is accepted by the picker but missing from the list, or the other way round.
    """)
    tester.look_for("Search results that do not cite the file the phrase came from.")
    tester.look_for("""
        Any sign that the hostile file made the gateway read a path outside the library.
    """)
