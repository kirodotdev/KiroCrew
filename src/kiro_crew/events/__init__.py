"""The Event service: hold subscriptions, and on a match send one event to an address.

It knows addresses only, never sessions, and never starts a turn: what an event means
is the Receiver's that drains the address (:mod:`kiro_crew.portable_events`). Imports
nothing from the gateway, so its rows and sends can run on their own.
"""
