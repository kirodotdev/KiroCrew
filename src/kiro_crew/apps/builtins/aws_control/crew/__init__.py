"""The aws-control app's crew image tree: the container runtime and its image producers.

``runtime/`` is the docker build context a remote crew's image is built from (deliberately
not a Python package), and ``scripts/`` holds the image producers and their planner. The
bundle that image copies in is written by core's crew bundle builder, ``kirocrew
crew-bundle`` (:mod:`kiro_crew.crew_packaging`); this app only consumes it.
"""
