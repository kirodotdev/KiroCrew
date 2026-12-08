"""How the crew log writer treats a job that failed: refused at once, or given up on alone.

The two questions the writer asks about a failed job's exception type, kept out of
``writer`` so that module stays under its size cap. Neither imports the storage layer
at module level: the writer is on the boot path and the store is not.
"""

from __future__ import annotations


def _is_refusal(failure: type[BaseException]) -> bool:
    """Whether retrying a *failure* of this type is pointless: it will be refused again.

    A ``CrewLogError`` is a REFUSAL, not a failure: the storage layer declines the entry
    before any byte is written, so the file is byte-identical and nothing about this
    process's next attempt is different. Either the entry does not fit the format, in
    which case the same verdict comes back every time, or ANOTHER PROCESS owns that
    unit's log -- ownership held for the life of the owning process, which no retry
    budget outlasts. Retaining either one would spend the whole budget on a verdict that
    will not change, and hold every later entry of that unit behind it while doing so --
    turning one refused entry into a stall for the log it is the only casualty of. So a
    refusal is a loss immediately, counted and named in the log; only an error that MIGHT
    clear -- an ENOSPC, an EIO, a filesystem that stopped answering, which is what this
    retention exists for -- is retried.

    A second gateway claiming a session whose writer is alive therefore loses its own
    entries, visibly, and writes nothing into the owner's file. That is the intended
    trade: the entries this process cannot write are counted, while the log keeps ONE
    writer's account of the turn instead of two interleaved ones.

    The errors module is imported here, on the first failure, rather than at the top:
    it is light, but the package it lives in is the storage layer this module keeps off
    the boot path.
    """
    from kiro_crew.crew_log.errors import CrewLogError

    return issubclass(failure, CrewLogError)


def _given_up_alone(failure: type[BaseException]) -> bool:
    """Whether a job that failed with *failure*, once its retries are spent, drops alone.

    A carrier lookup that could not be proven (``late_writes.CarrierUnreadable``): the job
    could not tell which unit its entry belongs in, which is a question about the slot and
    not about this unit's file, so the entries behind it keep their order through its
    retries and then land. Imported here, on the first failure, as :func:`_is_refusal`
    imports its error type.
    """
    from kiro_crew.crew_log.late_writes import CarrierUnreadable

    return issubclass(failure, CarrierUnreadable)
