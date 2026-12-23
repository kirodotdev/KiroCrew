"""The Kiro ghost mark for pages the server renders without the dashboard bundle.

The dashboard's own mark (``website/src/assets/kiro-ghost-mark.svg``), drawn white
for an accent tile, as a ``data:`` URI so a page needs no asset route and no
dashboard token: the Kiro Crew Server ``/connect`` pages
(:mod:`kiro_crew.kirocrew_server.connect_page`) and the gateway's connected-server
connect callback (:mod:`kiro_crew.dashboard.handlers.connected_servers_callback_page`).
"""

from __future__ import annotations

import base64

#: The mark's SVG source, white strokes and eyes on a transparent ground.
GHOST_MARK_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="210 80 805 1030" fill="none" '
    'stroke="#fff" stroke-width="80" stroke-linejoin="round"><path d="M398.554 818.914C316.315 '
    "1001.03 491.477 1046.74 620.672 940.156C658.687 1059.66 801.052 970.473 852.234 877.795C964"
    ".787 673.567 919.318 465.357 907.64 422.374C827.637 129.443 427.623 128.946 358.8 423.865C3"
    "42.651 475.544 342.402 534.18 333.458 595.051C328.986 625.86 325.507 645.488 313.83 677.785C"
    "306.873 696.424 297.68 712.819 282.773 740.645C259.915 783.881 269.604 867.113 387.87 823.88"
    '3L399.051 818.914H398.554Z"/><path fill="#fff" stroke="none" d="M636.123 549.353C603.328 54'
    "9.353 598.359 510.097 598.359 486.742C598.359 465.623 602.086 448.977 609.293 438.293C615.50"
    "4 428.852 624.697 424.131 636.123 424.131C647.555 424.131 657.492 428.852 664.447 438.541C67"
    "2.398 449.474 676.623 466.12 676.623 486.742C676.623 525.998 661.471 549.353 636.375 549.353"
    'H636.123Z"/><path fill="#fff" stroke="none" d="M771.24 549.353C738.445 549.353 733.477 510.0'
    "97 733.477 486.742C733.477 465.623 737.203 448.977 744.41 438.293C750.621 428.852 759.814 42"
    "4.131 771.24 424.131C782.672 424.131 792.609 428.852 799.564 438.541C807.516 449.474 811.74 4"
    '66.12 811.74 486.742C811.74 525.998 796.588 549.353 771.492 549.353H771.24Z"/></svg>'
)

#: :data:`GHOST_MARK_SVG` as an ``<img src>`` value.
GHOST_MARK_URI = "data:image/svg+xml;base64," + base64.b64encode(GHOST_MARK_SVG.encode()).decode()
