"""Story remote-phone, for an AI tester. It has no gate, so it only reports. ../../README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P2",
    sign_in="any",
    operator_steps=[
        "Scan the QR code or open the link on the test phone.",
        "Approve any tailnet or tunnel admin step the agent cannot reach.",
    ],
    known_issues="#22952",
    also={"placement": "phone"},
)
@agentic.machines("macos-arm64", "phone")
@agentic.budget(minutes=30)
@agentic.variant(
    "gateway-restarts-while-away",
    change="""
        After the phone is signed in and has had a reply, lock it for 15 minutes. Meanwhile restart
        the crew on the laptop (quit and reopen the app, or `kirocrew restart`) as an update would.
        Open the chat on the phone again: it must still be signed in and reconnect by itself, or say
        in plain words that the crew restarted and offer a one-tap way back in; it must never ask
        the user to scan a new code without saying why.
    """,
)
@agentic.variant(
    "iphone-safari",
    change="""
        The phone is an iPhone and the crew is opened in Safari, the way the QR code opens it, over
        the tunnel phone access sets up. Send a message, add the dashboard to the Home Screen and
        open it from there, then type a long message with the on-screen keyboard. The dashboard must
        load fully on the first open (never a blank page), the keyboard must not cover the message
        box, and a control that shows on hover elsewhere must work with one tap.
    """,
    known_issues="#9399 #25240 #14805",
)
@agentic.variant(
    "phone-chat-layout-and-return",
    change="""
        After the base steps: On the phone, open a new chat and look at the new-chat screen in
        portrait, with the browser window narrower than 640 px. Send "Write about 400 words on
        planning a weekend trip." and, while it streams, scroll up with a finger. Wait for the reply
        to finish. Then send another message, switch to another app for a minute and come back.
        Finally leave a long chat idle for several minutes and reopen it. Send "Count from 1 to 80,
        one number per line, slowly." and, while it streams, send the browser to the background
        (switch app, or lock the screen) for 30 s, then return. Expected: The new-chat screen at a
        width under 640 px shows the cards, the greeting and the memory chip, and the rows are one
        line each. Scrolling up while the reply streams keeps the view where the finger left it.
        After sending and returning from another app the chat lands at the bottom, and a long-idle
        chat opens at its end. After returning from the background during a long reply, the full
        reply is shown with no duplicated text.
    """,
    known_issues="#9391 #9551 #12272 #13703 #13834 #14630 #17176",
)
@agentic.variant(
    "phone-images-tables-keyboard",
    change="""
        Before the phone steps, put four small test images in the phone's photo roll. After the base
        steps: Send a message with the four test images attached. Open them from the message, swipe
        between them, then pull down on the viewer. Send "Show me a table with 10 columns, A to J,
        and 3 rows of sample numbers." and try to read the whole table on the phone. Tap the message
        box so the keyboard opens, tap the + menu in the composer, then close the keyboard.
        Expected: The four images open as pages with a counter (for example 2 of 4), swiping moves
        between them, and pulling down closes the viewer. The 10-column table scrolls sideways, with
        a visible cue that there is more to the right. Opening the keyboard does not zoom the page,
        and the + menu stays next to the composer after the keyboard closes.
    """,
    known_issues="#420 #5509 #9190 #10608 #15850",
)
@agentic.variant(
    "phone-terminal",
    change="""
        Before the phone steps, put a text file of about 100 KB on the phone's clipboard. After the
        base steps: Open the built-in terminal on the phone and paste the 100 KB text file into it.
        Use the on-screen Copy and Paste keys, and drag-select a line from the middle of the
        scrollback. Send the browser to the background while the terminal tab is open, wait 30 s and
        return. Expected: The whole 100 KB paste arrives, the Copy and Paste keys work, and
        drag-selecting in the scrollback works. Back from the background, the terminal tab shows a
        reconnect banner and the session recovers on its own.
    """,
    known_issues="#5589 #6560 #6562 #6564 #8070",
)
@agentic.variant(
    "phone-artifacts-library",
    change="""
        Before the phone steps, on the laptop ask the agent for one small artifact (a page with a
        heading and a table). After the base steps: Open the Artifacts library on the phone and open
        the artifact made earlier. Expected: The Artifacts library has a usable phone layout, an
        artifact opens to its body, and side panels use the full screen width.
    """,
    known_issues="#3882 #4151 #4246",
)
@agentic.variant(
    "tailscale-cli-refused",
    change="""
        Tailscale is installed on the laptop with Homebrew, and the sandbox refuses to run its
        command-line tool, as in a locked-down profile. Open phone access in Settings. The dashboard
        must report Tailscale as installed but refused by the sandbox, and say in plain words what
        to allow or which alternative to use. It must not say Tailscale is missing.
    """,
    known_issues="#19219",
)
@agentic.variant(
    "android-inapp-download",
    change="""
        The phone is an Android phone and the crew link is opened from a chat app, so it loads in
        that app's in-app browser. Open the Artifacts library, open the artifact made earlier and
        tap Download. The file must download, or the page must say how to open the link in the
        phone's own browser.
    """,
    known_issues="#26152",
)
@agentic.variant(
    "chat-history-on-phone",
    change="""
        Instead of the main steps, after the same setup do these. Operator first: Open the crew on
        the test phone (iPhone and an Android phone if available) and keep it signed in. Operator
        first: Stop the gateway or turn the network off on request, and turn it back on afterwards.
        Step 1: On the phone open the session drawer, create a new chat, close the drawer and press
        Back. Step 2: On an iPhone in Safari swipe the session list starting on a row. Then
        long-press a row. Step 3: Make nested folders at least five levels deep with chats in them.
        On the phone use move-to-folder on a chat. Step 4: In the mobile drawer close a chat with
        its row Close button. Open the on-screen keyboard on iOS and look at the search box. Select
        text near the edge of the screen. Step 5: Open the mobile session menu of a chat that lives
        in a folder. Step 6: Take the gateway offline (or turn off the network). Open the folder
        menu and the New menu. Step 7: While the gateway is offline try to rename a chat. Check 1:
        The new chat stays after the drawer closes. Back goes to the chat you were on before, and
        swiping closes the drawer. Check 2: The list scrolls when swiped from a row, and a
        long-press picks the row up to drag. Check 3: Every folder at every depth can be reached in
        the move-to-folder list. Check 4: The drawer stays open after Close. The search box is still
        visible above the keyboard. Selecting text near the edge does not toggle the drawer. Check
        5: The menu has "New session in this folder" and it creates a chat in that folder. Check 6:
        Items that need the gateway are dimmed and show the reason. Nothing is clickable that cannot
        work. Check 7: Rename is blocked with the reason shown, and nothing is lost silently, so the
        old name stays. Watch for: Edge swipes that go back in the browser instead of closing the
        drawer. Watch for: Dimmed items that give no reason when tapped.
    """,
    known_issues="#8209 #8516 #7295 #4221 #21988 #23412 #8529 #8619 #14220 #20749 #10920",
)
@agentic.variant(
    "chat-history-on-phone-iphone-safari",
    change="""
        Run the chat-history-on-phone variant with this change: Run the whole story on an iPhone in
        Safari opened from the QR code. The page must load fully on the first open, the keyboard
        must not cover the message or search box, and every control that shows on hover elsewhere
        must work with one tap.
    """,
)
@agentic.variant(
    "chat-history-on-phone-android-chrome",
    change="""
        Run the chat-history-on-phone variant with this change: Run the whole story on an Android
        phone in Chrome. The system Back gesture must behave as the in-app Back, and the drawer must
        close on swipe.
    """,
)
@agentic.variant(
    "home-screen-app",
    change="""
        Instead of the main steps, after the same setup do these. Operator first: Use the test
        iPhone (and an iPad if there is one), already set up for phone access the way the
        dashboard's Phone access guide says. Operator first: Scan the QR code or open the link on
        the device when asked. Step 1: In Safari on the iPhone open the dashboard over the tailnet
        link phone access gives, add it to the Home Screen, and open it from there. Look at the top
        bar and the composer near the notch. Step 2: In the dashboard on the computer make a new
        phone sign-in link, and open it on the iPhone, which already has the home-screen app. Step
        3: Ask "Find one open issue in a public GitHub repo and link it." Tap the reference link in
        the reply once. Step 4: Tap the message box so the keyboard opens. Then open the terminal
        and type in it. Step 5: While the crew's computer is busy restarting its gateway (quit and
        reopen the app, or `kirocrew restart`), open the dashboard on the phone. Step 6: On an iPad,
        tap the message box, then hide the keyboard. Check 1: The top bar and the composer are clear
        of the notch and the home bar. Check 2: The sign-in link signs the phone in, with the
        home-screen app already installed. Check 3: The link opens on the first tap. Check 4: The
        message box and the terminal both stay above the keyboard. Check 5: The dashboard loads once
        the gateway is back; until then it shows a page that says what is wrong, never a blank
        screen. Check 6: The header comes back into view after the keyboard hides. Watch for:
        Whether the home-screen app keeps the sign-in after the phone restarts.
    """,
    known_issues="#5463 #9518 #9540 #9656 #15137 #17366 #24877 #25142 #25370 #25483",
)
@agentic.variant(
    "home-screen-app-full-browser-storage",
    change="""
        Run the home-screen-app variant with this change: In a desktop browser fill the dashboard's
        site storage until it is full (for example open many chats with long drafts, or use the
        browser's developer tools to fill local storage with junk), then reload. The dashboard still
        loads.
    """,
    machines=["ubuntu-24.04-desktop"],
    known_issues="#11752",
    also={"placement": "local"},
)
def test_remote_phone(tester):
    """Reach my running crew from my phone

    As someone with a crew running on my laptop or server, I want to open it on my phone, so that I
    can check on and talk to my agent when I am away from my desk.
    """
    tester.play("""
        In the dashboard, find phone access (Settings → Overview → Phone access) and follow it.
    """)
    tester.play("""
        Install or approve whatever it asks for (Tailscale, a tunnel), following only the on-screen
        steps.
    """)
    tester.play("""
        Open the crew on the phone and send "Say hello and tell me one thing you can do for me."
    """)
    tester.play("Lock the phone for a few minutes, unlock it, and continue the chat.")

    tester.check("""
        The phone setup is a guided flow, and each external step (tailnet admin approval, MagicDNS)
        is named before the user needs it.
    """)
    tester.check("The phone can sign in from the QR or link without typing a token.")
    tester.check("The chat works on a phone screen and resumes after the phone sleeps.")
    tester.check("""
        Settings that are refused through a tunnel say so on the phone rather than failing silently.
    """)

    tester.look_for("""
        Whether a Homebrew-installed tailscale is refused, and whether the message explains the
        alternative.
    """)
