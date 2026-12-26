"""The remote-crew image tree: the container runtime and its image producers.

``runtime/`` is the docker build context a remote crew's image is built from (deliberately
not a Python package), and ``scripts/`` holds the image producers and their planner. The
bundle that image copies in is written by core's crew bundle builder, ``kirocrew
crew-bundle`` (:mod:`kiro_crew.crew_packaging`).
"""

from pathlib import Path

#: The crew container runtime: the Docker build context the remote-crew images are
#: built from (``Dockerfile``, ``Dockerfile.crew``, ``Dockerfile.microvm``,
#: ``container/``, ``vendor/``).
RUNTIME_DIR = Path(__file__).resolve().parent / "runtime"
