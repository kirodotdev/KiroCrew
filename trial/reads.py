"""Native Windows: how Crew reads its deny settings, by each reader. argv: label.

The data home is the one in KIROCREW_HOME, a made-up folder.
"""

import sys

from kiro_crew import hooks
from kiro_crew.config import loosening_provenance
from kiro_crew.config.loader import denied_commands_path
from kiro_crew.dashboard.handlers import security

path = denied_commands_path()
print(
    f"  {sys.argv[1]}: file there {path.exists()},",
    "gate", hooks.load_denied_commands_state(),
    "page", security._read_denied_data(),
    "save", security._read_denied_strict(),
    "pending", loosening_provenance.pending_changes(),
)
