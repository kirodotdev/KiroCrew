"""Scheduling: at a time, send one event to an address.

Today's cron jobs keep their own store and their own path (``kiro_crew.cron``). This package
runs a second cron engine, on a store of its own, for jobs that send to an address instead
(:mod:`kiro_crew.scheduling.chat_wakes`). Design: issue #59689.
"""
