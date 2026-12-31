"""What :mod:`kiro_crew.agent_scratch` raises when a scratch path leaves its boundary.

Callers name both classes through ``agent_scratch``, which imports them from here.
"""

from __future__ import annotations


class ScratchBoundaryError(Exception):
    """A scratch path is a link, so writing through it would leave the boundary.

    Deliberately NOT an ``OSError``. Every write site in ``agent_scratch`` carries an
    ``except OSError`` branch meaning "the write did not happen, and the grace-window
    rule covers an unowned dir", and a planted link is not a failed write, so
    it must not read as one.

    The same event has two right answers, which is why the two raise sites are
    handled differently:

    * from :func:`agent_scratch.allocate_scratch` no child exists yet, and
      scratch is hygiene rather than a spawn prerequisite -- the spawners catch
      this beside ``OSError`` and spawn with inherited temp.
    * from :func:`agent_scratch.record_owner` a child is already LIVE and is
      aiming an unsandboxed gateway write at a path of its own choosing -- the spawners'
      live-process guard reaps it, which stops the attempt instead of declining
      one write of it.
    """


class SharedScratchJoinError(ScratchBoundaryError):
    """A live process could not JOIN the owner marker of a tree it INHERITED.

    Raised by the spawners at their :func:`agent_scratch.adopt_owner` site only --
    never for the process's own directory -- so a caller that inherits on behalf of a
    slot (``session_background.get_bg_session``) can tell "the inherited tree
    is unjoinable" apart from "this process's own marker was tampered with":
    the first is grounds to abandon the inherit and spawn again on a fresh
    tree, the second says nothing about the inherited tree, which still holds
    the sessions' staged work and must be kept for the next attempt.
    """
