"""The owner modules of ``kiro_crew.session_allocation``, lowest layer first.

* ``errors`` -- the refusals the allocation boundary raises, and the ending fence's wait
  bound.
* ``cold_start_reads`` -- the reads a cold start makes about the session it starts:
  its worker tool limits, the Crew OAuth bridge, a held KAS sub-agent's denies, whether
  the edition hides anything from its agent, whether its key is a crewmate's worker,
  whether it is a Bot chat with app servers recorded, and whether a resume would move it
  out of its own folder.
* ``companions`` -- companion and run runtimes: the shared processes a parent session's
  subagents and a run's task sessions run on.
* ``memory_policy`` -- the KAS memory request a cold-started provider makes for its
  session, and whether that memory setting rules out a warm-pool provider.
* ``eviction`` -- ending a registered session a claim cannot hand out: a dead one, one
  flagged for an account change, or one spawned under a looser ``agent.sandbox`` tier.
* ``pool_claim`` -- the model checks a warm-pool claim makes before it switches the
  claimed process, and the pool template's own model pick.
* ``scratch_cwd`` -- whether a resume drops a recorded cwd its new process cannot read
  (a hidden scratch tree), and the chat notice that it did.
* ``get_or_create`` -- ``SessionAllocationService.get_or_create``: claim the live session
  for a key, or cold-start one.

``kiro_crew.session_allocation`` imports every module here, binds their
``SessionAllocationService`` members on the class, and stays the import path for every
project name it bound before they existed. A module here never imports it at run time.
"""
