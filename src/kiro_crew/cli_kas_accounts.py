"""``kirocrew kas accounts list|remove`` and the ``--account`` flag of ``kas login|whoami|logout``.

A named account is a second Kiro sign-in held beside the gateway's own (``system``),
in its own vault (:mod:`kiro_crew.kas_accounts`). Every chat still runs on
``system``; these verbs only add, sign in, sign out, show and remove the others.
Without ``--account`` every verb acts on ``system`` and prints what it printed before.

Operator-facing and host-only, like the other ``kas`` verbs: the agent can neither
read the vault nor write the config these change.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any


def add_account_flag(parser: Any, *, label: bool = False) -> None:
    """Add ``--account <id>`` (and with *label*, ``--label <text>``) to a sign-in verb."""
    parser.add_argument(
        "--account",
        default="",
        help="A named Kiro sign-in (see `kirocrew kas accounts`); default: the gateway's own",
    )
    if label:
        parser.add_argument(
            "--label",
            default="",
            help="Display label; adds the account --account names, or relabels it",
        )


def add_accounts_parser(sub: Any) -> None:
    """Attach ``accounts list|remove`` to the ``kas`` subparsers."""
    accounts = sub.add_parser("accounts", help="List or remove named Kiro sign-ins")
    verbs = accounts.add_subparsers(dest="accounts_action")
    verbs.add_parser("list", help="List the named Kiro sign-ins and whether each is signed in")
    remove = verbs.add_parser("remove", help="Sign a named account out and remove it")
    remove.add_argument("account", help="The account id")


def named_store(args: argparse.Namespace, *, adding: bool = False) -> Any:
    """The token store ``--account`` names, ``None`` for ``system``, or an exit code.

    Prints the refusal and returns ``2`` for a malformed id, a host where named
    accounts are not offered, or an id with no label (*adding* with ``--label``
    adds it first). A store is returned only for an account that exists.
    """
    account = getattr(args, "account", "") or ""
    if not account or account == "system":
        return None
    from kiro_crew import kas_accounts as accounts
    from kiro_crew.config.kas_accounts_field import is_account_id

    if not is_account_id(account):
        print(
            f"❌ {account!r} is not an account id: use 1-32 of a-z, 0-9 and -, not 'system'.",
            file=sys.stderr,
        )
        return 2
    reason = accounts.not_offered_reason()
    if reason:
        print(f"❌ named Kiro sign-ins are not offered on {reason}.", file=sys.stderr)
        return 2
    try:
        known = accounts.labels()
    except accounts.AccountsUnreadable as exc:
        print(f"❌ could not read the Kiro Crew config: {exc}", file=sys.stderr)
        return 1
    label = getattr(args, "label", "") or ""
    if account not in known or (adding and label and known[account] != label):
        if not (adding and label):
            print(
                f"❌ no Kiro account {account!r}. Add it with `kirocrew kas login "
                f"--account {account} --label <text>`.",
                file=sys.stderr,
            )
            return 2
        try:
            accounts.set_label(account, label)
        except ValueError as exc:
            print(f"❌ {exc}", file=sys.stderr)
            return 2
        except accounts.AccountsNotSaved as exc:
            print(f"❌ could not write the Kiro Crew config: {exc}", file=sys.stderr)
            return 1
        except accounts.AccountsUnreadable as exc:
            print(f"❌ could not read the Kiro Crew config: {exc}", file=sys.stderr)
            return 1
        try:
            effective = accounts.labels().get(account)
        except accounts.AccountsUnreadable as exc:
            print(f"❌ could not read the Kiro Crew config: {exc}", file=sys.stderr)
            return 1
        if effective != label.strip():
            print(
                f"❌ account {account} was saved to config.json, but config.local.json "
                "sets agent.kas_accounts; change it there.",
                file=sys.stderr,
            )
            return 1
    return accounts.store(account)


def accounts_cmd(args: argparse.Namespace) -> int:
    """Dispatch ``kas accounts list|remove``."""
    action = getattr(args, "accounts_action", None)
    if action == "list":
        return _list()
    if action == "remove":
        return _remove(args.account)
    print("usage: kirocrew kas accounts {list,remove}", file=sys.stderr)
    return 2


def _list() -> int:
    from kiro_crew import kas_accounts as accounts
    from kiro_crew.auth.whoami import resolve_signed_in

    try:
        known = accounts.labels()
    except accounts.AccountsUnreadable as exc:
        print(f"❌ could not read the Kiro Crew config: {exc}", file=sys.stderr)
        return 1
    if not known:
        print("No named Kiro accounts. Every chat runs on the default sign-in (system).")
        return 0
    for account, label in sorted(known.items()):
        try:
            signed_in = resolve_signed_in(accounts.store(account)) is not None
        except ValueError:
            signed_in = False
        state = "signed in" if signed_in else "not signed in"
        print(f"{account}\t{label}\t{state}")
    return 0


def _remove(account: str) -> int:
    from kiro_crew import kas_accounts as accounts
    from kiro_crew.auth.store import TokenStoreError
    from kiro_crew.config.kas_accounts_field import is_account_id

    if not is_account_id(account):
        print(f"❌ {account!r} is not a named account id.", file=sys.stderr)
        return 2
    try:
        had = accounts.remove(account)
    except (accounts.AccountsUnreadable, accounts.AccountsNotSaved, TokenStoreError) as exc:
        print(f"❌ the account was not fully removed: {exc}", file=sys.stderr)
        return 1
    print(f"Removed Kiro account {account}." if had else f"No Kiro account {account}.")
    return 0
