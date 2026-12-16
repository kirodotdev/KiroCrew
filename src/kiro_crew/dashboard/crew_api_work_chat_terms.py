"""What a chat an app opens with ``crew.chat`` is called and limited by, in one place.

``POST /v1/conversations`` with ``crew.chat`` (``crew_api_chat_conversations``) opens
a chat in the owner's sidebar for an app that holds :data:`SCOPE`. Pure data: no
import of another Kiro Crew module, so ``local_authorization`` can read it for the
consent text and the slot metadata codec for the label key.
"""

from __future__ import annotations

from typing import Final

#: The scope an app credential needs to open, archive and close its chats.
SCOPE: Final = "chats:write"
#: Sent with a grant request that asks for :data:`SCOPE`.
NOTICE: Final = (
    f"With {SCOPE} this app can open chats in your sidebar, name them, file them in "
    "folders it makes and give them tags you already have, and close them. Each chat "
    "shows the app's name. You can read and type in these chats, and the app reads "
    "everything said in them, what you type included. Tool calls wait for your answer, "
    "except calls you let this app run unattended. You can pause the app or revoke it at any time."
)
#: The slot key of a chat an app opened: this, then the conversation's hex. It starts
#: with ``crew_api_app_turn.GRANT_SLOT_PREFIX``, so a session key alone still says the
#: session was a grant's after its slot is gone.
SLOT_PREFIX: Final = "resp-g-c-"
#: The metadata line key, and the slot attribute, of the label that says which app
#: opened the chat: ``{"id": <grant id>, "name": <the grant's client name>}``.
LABEL_KEY: Final = "crew_chat_app"
LABEL_ATTR: Final = "_crew_chat_app"
#: The longest title a chat row carries (``crew_api_chat_rows``), and the longest
#: folder name the sidebar keeps (``chat_folders_records.create_folder_record``).
TITLE_MAX: Final = 80
FOLDER_MAX: Final = 100
#: Bound the conversation record's memory and disk size, well above the few tags
#: a sidebar chat shows. The owner-made vocabulary limits names to 60 characters:
#: 100 names hold at most 6,000 name characters (~6 KiB for ASCII, before JSON).
TAGS_MAX: Final = 100
