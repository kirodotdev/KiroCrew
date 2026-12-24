"""Kiro Crew Server: runner pools.

A pool groups runners an organization enrolls (by hand, or autoscaled on EKS or
ECS), says who may use them and how long a lease may hold its runner. Modules:
:mod:`.model` (settings, facts, requirements, demand), :mod:`.placement` (which
runner), :mod:`.store_pools` (records), :mod:`.leases` (a lease's life),
:mod:`.api` (the ``/api/v1/compute`` and ``/api/v1/leases`` routes) and
:mod:`.runner_routes` (enrollment, token rotation and the scale endpoint).
Kept import-light: :mod:`~kiro_crew.kirocrew_server.store` imports the records
module from here. Contract: ``docs/system-specs/modules/kirocrew-server.md``
section 4, Runner pools.
"""
