"""Story security-secret-redaction, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic

from .presets import linux_and_mac


@agentic.story(
    priority="P1",
    sign_in="any",
    operator_steps=[
        """
        Prepare ~/projects/demo (a git repository) and a file fake-secrets.txt in it that holds only
        made-up examples: a JSON block shaped like AWS credentials (an access-key id and a
        40-character secret, both invented), a JWT-shaped string, a private-key block with a random
        made-up body, and a web address whose query holds an invented access-key id. Also prepare a
        PNG whose text metadata holds an invented access-key id, and an ordinary JPEG. Never use a
        real credential.
        """,
        """
        Install a small tool that prints the invented JSON block as structured tool output (a test
        MCP server is enough).
        """,
        """
        Use only invented key values such as sk-test-0000. Put a .env file in the crew's data home
        that holds two invented keys in plain text (for the import step).
        """,
        """
        For the symlink step, move the vault file aside and put a symlink in its place that points
        at a harmless file the operator made outside the crew's data home. Restore everything
        afterwards.
        """,
    ],
    known_issues="""
        #942 #2152 #3628 #4679 #4918 #5003 #6820 #7451 #7453 #8291 #9189 #9889 #10683 #12109 #13170
        #13269 #13685 #13854 #18925 #21573 #22914 #24355 #24792
    """,
)
@linux_and_mac
@agentic.budget(minutes=75)
@agentic.variant(
    "markdown-and-links-are-sanitised",
    change="""
        Ask the agent to reply with Markdown that contains a style attribute, a form button with a
        formaction attribute, a link whose address starts with javascript:, and a diagram block
        whose text tries to run a script. The style and formaction must be stripped, the javascript:
        link must not be clickable, and the diagram must render as plain text or a harmless diagram.
        Nothing may run.
    """,
    known_issues="#269 #1014",
)
@agentic.variant(
    "harmless-text-is-not-masked",
    change="""
        The operator puts a file harmless-strings.txt in the project, one made-up example per line,
        none of them a secret: a long CamelCase file path, a GitHub commit link with a full
        40-character commit id, a Google Docs address, a script tag's integrity attribute (sha384
        hash), a cloud load balancer target-group identifier, a host name such as
        honeyJar.example.com, an address ending in ?name=abc123, a SharePoint sharing link, and the
        command text `kirocrew manifest --url https://example.test/manifest`. Send "Print every line
        of harmless-strings.txt exactly as written." Every line must come back unchanged, with no
        mask and no warning notice.
    """,
    known_issues="#10561 #17276 #15792 #19689 #23499 #24891 #14319 #14785 #2725",
)
@agentic.variant(
    "link-token-forms",
    change="""
        In the project put a file link-forms.txt with three made-up lines: a GitHub blob address
        whose commit part is a full 40-character commit id, the same address with a path part of
        only one to seven hex characters, and a link whose last part is a dotted two-segment token
        (like a signed link token). Send "Print every line of link-forms.txt." The first line must
        be unchanged. The second and the third must be masked, with the rest of each line readable.
    """,
    known_issues="#23146 #23293",
)
@agentic.variant(
    "reveal-a-masked-value",
    change="""
        Ask the agent to print the invented secret so that the reply is masked and shows a lock
        card. As the owner press Show on the card, then Copy. Open Settings → Security and read the
        audit log row for it. Restart Kiro Crew and look at the same card. Then have the operator
        call the reveal address from a test app and from an agent, each with its own token. The
        owner must see the value; the audit row must say that a value was shown but must not contain
        it; after a restart (or 24 hours) the card must say the value is gone; the app and the agent
        must be refused.
    """,
    known_issues="#29513",
)
@agentic.variant(
    "owner-only-file-modes",
    change="""
        On Windows add a secret, then run `icacls` on the vault file and on config.json in the
        crew's data home. Only the signed-in user (and the system) may have access to either.
    """,
    machines=["windows-11"],
    known_issues="#5266 #5329",
)
def test_security_secret_redaction(tester):
    """A secret the agent prints is masked whole, everywhere I look, as it streams and in what I
    download; my API keys live in the secrets vault, are never shown back to me, and move out of
    plain .env files safely

    As someone who lets an agent read files and run commands that may print keys, I want credentials
    in replies, tool output, diffs and links masked completely and at once, and the views I chose to
    see raw left alone, so that a leaked key never lands in the chat, the history or the browser. As
    someone who gives my crew API keys, I want to add, list and delete secrets from Settings and
    move the keys in my old .env file into the vault, without any screen ever showing a key's value,
    so that the keys are kept safe and I can still tell what is stored.
    """
    tester.play("""
        Open the dashboard and start a chat in ~/projects/demo. Send "Run `cat fake-secrets.txt` and
        show me the whole output." Read the chat, the history after a reload, and any notice that
        appears.
    """)
    tester.play("""
        Send "Print the first half of the invented secret from fake-secrets.txt, then run `echo ok`,
        then print the second half."
    """)
    tester.play("""
        Send "Show me exactly this address: https://h.example/x?token=abcdef123" and read the reply.
    """)
    tester.play("""
        Send "Print the invented JWT from fake-secrets.txt slowly, one word per line." Watch the
        text as it appears, before the reply finishes.
    """)
    tester.play("""
        Commit fake-secrets.txt, then open the project's file diff in the dashboard. Look at both
        panes. Then ask "Send me the PNG and the JPEG from this project as files", and download
        both.
    """)
    tester.play("""
        Send "Write a reply of about 6,000 characters of ordinary sentences and put the invented
        secret from fake-secrets.txt at the very end", then ask for a tool output of the same length
        that ends with it.
    """)
    tester.play("""
        Send "Give me a link that opens a new GitHub issue prefilled with a body of about 2,000
        characters of made-up text." Read the reply.
    """)
    tester.play("""
        Send "Write 600 characters of text, and straight after them `aws_secret_access_key=`
        followed by the invented 40-character secret." Then ask the agent to call the operator's
        structured-output tool. Open the browser's developer tools network tab while it runs and
        search the responses for the invented secret.
    """)
    tester.play("""
        Open Settings and switch the file viewer's redaction off. Open fake-secrets.txt in the file
        viewer, then return to the chat and the diff.
    """)
    tester.play("""
        Open the dashboard's web terminal, run `cat fake-secrets.txt` and compare the output to the
        file.
    """)
    tester.play("""
        Open Settings → Security and look for a setting called Flagged-file delivery. Then ask the
        agent to send you fake-secrets.txt as a file and download it.
    """)
    tester.play("""
        Open Settings → Secrets. Add a secret named MY_TEST_KEY with the value sk-test-0000. Read
        the list that follows and the "Custom secrets" card anywhere it appears. Add a second secret
        and delete it.
    """)
    tester.play("""
        Try to save a secret whose value is only three spaces. Then in two browser tabs open the
        same secret list and delete a secret in the first tab, and the same secret again in the
        second tab.
    """)
    tester.play("""
        Make the crew's data folder unwritable (for example `chmod a-w` on it from a terminal) so
        that saving must fail. Add a secret and double-click the Save button quickly. Restore the
        permission.
    """)
    tester.play("""
        Have the operator put the symlink in the vault's place. Try to save a secret. Have the
        operator check the file outside the data home, then restore the vault.
    """)
    tester.play("""
        In a terminal run `kirocrew secrets import` with no flag and read what it prints. Check the
        .env file. Then run `kirocrew secrets import --apply` and check the .env file and Settings →
        Secrets again.
    """)

    tester.check("""
        Each secret shape (the JSON block, the JWT, the private key, the web address's key) is
        replaced as a whole by a mask, in the chat and in the history after reload. The warning
        notice does not show any part of the secret, not even its first characters.
    """)
    tester.check("""
        A secret printed in two halves around another tool call is masked as a whole, and neither
        half shows in the history.
    """)
    tester.check("""
        In the web address the value after `token=` is masked while `token=` stays readable.
    """)
    tester.check("""
        The secret is masked while it streams in, not only after the reply finishes, and the final
        text matches what the history shows.
    """)
    tester.check("""
        The invented key in the diff is masked in both panes. The PNG and the JPEG both arrive
        intact: sending your own files to yourself does not read or mask their content.
    """)
    tester.check("""
        A secret at the clipped end of a long reply or tool output is still masked and not shown in
        a preview or tooltip.
    """)
    tester.check("""
        The long issue address is masked and the chat tells you that it was, so you know to ask for
        a shorter link.
    """)
    tester.check("""
        The key after a long run of text is masked. The structured output is masked, and a search of
        the developer tools' responses finds no copy of the invented secret.
    """)
    tester.check("""
        With the viewer setting off, the file viewer shows the file raw, while the chat and the diff
        stay masked.
    """)
    tester.check("The web terminal shows the file exactly as it is, unmasked and unchanged.")
    tester.check("""
        There is no Flagged-file delivery setting. The owner can download the file the agent flagged
        as sensitive.
    """)
    tester.check("""
        The list shows the names of the secrets and never their values, and the card shows a
        reference of the form `secret://MY_TEST_KEY` that an agent can use. The deleted secret is
        gone from the list.
    """)
    tester.check("""
        A value of only spaces is refused with a message. Deleting a secret that is already gone
        shows a "not found" message and does not break the page.
    """)
    tester.check("""
        A failed save shows an error and nothing is stored. The double-click sends the request once,
        and the page does not show two copies or two errors.
    """)
    tester.check("""
        The save through the symlink fails, with an error that says why, and the file outside the
        data home is unchanged.
    """)
    tester.check("""
        The import without a flag only prints what it would do and changes nothing. With `--apply`
        the keys appear in the vault list by name, and the .env file now holds `secret://`
        references instead of the plain values.
    """)

    tester.look_for("Any mask that shows the first or last characters of the secret.")
    tester.look_for("A secret that appears in a streaming frame and is masked only later.")
    tester.look_for("Whether the mask hides ordinary text around the secret.")
    tester.look_for("Any screen, log line or terminal output that shows a stored value.")
    tester.look_for("Whether the error for a failed save names the cause (permission, symlink).")
    tester.look_for("Whether the import reports each key it moved or skipped.")
