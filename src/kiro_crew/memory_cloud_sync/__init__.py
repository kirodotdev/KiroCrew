"""Cloud sync of Crew's own memory through Kiro's memory service.

Crew keeps recording and reading memory in its local stores. A background pass copies
this instance's saved memory up to the signed-in person's Kiro account, where Kiro
Files shows it and a new Crew instance can load it. Nothing comes down to the stores:
a memory the person deleted in Kiro Files is deleted in the account only, and its
local copy stays and is not sent again.

* :mod:`.control` is whether this Crew may exchange memory with the account at all:
  the owner's setting and the installed security policy.
* :mod:`.kinds` names the kinds of item, and sends a kind only when a restore can
  rebuild it.
* :mod:`.instance` is which Crew instance this data home is.
* :mod:`.records` names the instance's cloud partitions and maps an item to a record.
* :mod:`.cloud` is the memory operations of the Kiro BFF.
* :mod:`.state` is what this machine remembers about what it sent.
* :mod:`.local` reads the stores through Crew's own memory provider.
* :mod:`.engine` runs one pass: note what the account removed, send the memory up.
* :mod:`.service` decides when a pass runs and what it covers.
* :mod:`.erase` deletes this instance's memory from the account when its owner asks.
"""
