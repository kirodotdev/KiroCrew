# Only the deny rules held for a person ask in YOLO; every other rule's stop ends at Trust

Summary: A deny rule held for a person sits at the YOLO stop whenever it is on; any other rule's highest stop is Trust, and only an organization's policy (`deny_rule_min_stop`) can hold one at YOLO; supersedes the scope-stop entry of 2026-12-15 in part.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-21
Supersedes: 2026-12-15-each-deny-rule-has-a-scope-stop-and-trust-shows-its-card-by-default.md (in part: a held rule's default stop, and the YOLO stop for any other rule)

## Decision

A deny rule held for a person (`deny_scope.HELD_FOR_A_PERSON_*`) sits at the YOLO stop whenever it is on, so its card shows on every call in every mode and Settings offers only on or off for it; any other rule's highest stop is Trust, a YOLO stop written for one earlier reads as Trust, and only an organization's policy (`deny_rule_min_stop`) can still hold a rule at YOLO; a keystone file that cannot be read still answers for no mode.

## Why

- The owner's rule: YOLO shows a card only for the class held for a person, so a YOLO stop on any other rule could only break it.
- A held rule used to stop at Trust by default, so a live YOLO ran a disk wipe or a push to a protected branch with no card, the reverse of the same rule.
- A policy minimum is an organization's own ceiling, which no owner setting lowers.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56881#issuecomment-7938790210 -- the owner's ruling, restated on the pull request that adds this entry.
