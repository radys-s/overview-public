"""Commands for the outside sources: the secrets they need, and `connect`, which asks for
every address and login in one go."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from overview import days, secrets
from overview.collectors import i4, mail, microsoft, openrouter
from overview.config import (
    Config,
    ConfigError,
    default_config_path,
    default_data_dir,
    load_config,
    parse_config,
)

SIGN_IN_STEPS = (
    "A window opens on Microsoft's Assignments page and Microsoft's sign-in pops up over"
    " it. Sign in with your school account, answer Yes to 'Stay signed in?', wait until"
    " your assignments show, then close the window."
)


def expected_secrets(cfg: Config) -> list[tuple[str, str]]:
    """Every secret the config asks for, with what to put in it."""
    names = [("calendar", "the secret address in iCal format of a Google Calendar")]
    names.append((openrouter.SECRET, "OpenRouter management key, to count its tokens"))
    names += [(mail.secret_name(a), f"app password of {a.address}") for a in cfg.mail_accounts]
    if cfg.i4_user:
        names.append((i4.SECRET, f"i4 password of {cfg.i4_user}"))
    return names


def cmd_secret_set(args: argparse.Namespace) -> int:
    if sys.stdin.isatty():
        value = getpass.getpass(f"{args.name} (not shown): ")
    else:
        value = sys.stdin.read()
    try:
        secrets.store(args.name, value.rstrip("\r\n"))
    except secrets.SecretError as exc:
        print(f"secret: {exc}", file=sys.stderr)
        return 1
    print(f"secret: {args.name} stored in the keyring")
    return 0


def cmd_secret_forget(args: argparse.Namespace) -> int:
    try:
        secrets.forget(args.name)
    except secrets.SecretError as exc:
        print(f"secret: {exc}", file=sys.stderr)
        return 1
    print(f"secret: {args.name} removed")
    return 0


def cmd_secret_list(args: argparse.Namespace) -> int:
    try:
        cfg = load_config()
        for name, what in expected_secrets(cfg):
            state = "stored" if secrets.lookup(name) else "missing"
            print(f"  {name:<16} {state:<8} {what}")
    except (ConfigError, secrets.SecretError) as exc:
        print(f"secret: {exc}", file=sys.stderr)
        return 1
    return 0


def _signed_in(until) -> int:
    if until is None:
        print("microsoft: not signed in: run `overview microsoft signin`")
        return 1
    print(
        f"microsoft: signed in; the browser keeps it until {days.fmt(until, '%-d %b %Y')},"
        " unless the school asks for a new sign-in sooner"
    )
    return 0


def cmd_microsoft_signin(args: argparse.Namespace) -> int:
    print(SIGN_IN_STEPS)
    return _signed_in(microsoft.sign_in(load_config()))


def cmd_microsoft_status(args: argparse.Namespace) -> int:
    return _signed_in(microsoft.status(load_config()))


def _quoted(text: str) -> str:
    """`text` as a TOML string."""
    return json.dumps(text, ensure_ascii=False)


def add_to_config(path: Path, data_dir: Path, text: str) -> Config:
    """Append the TOML `text` to the config file, if the result is still a valid config.

    Otherwise raise ConfigError and leave the file as it was. The file is saved readable by
    its owner only, because what is added are private addresses.
    """
    new = path.read_text(encoding="utf-8").rstrip("\n") + "\n\n" + text.strip("\n") + "\n"
    try:
        cfg = parse_config(tomllib.loads(new), data_dir)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"the change would make {path} unreadable: {exc}") from None
    part = path.with_name(path.name + ".part")
    part.unlink(missing_ok=True)
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(new)
    part.replace(path)
    return cfg


def mail_name(address: str, taken: Collection[str]) -> str:
    """A config name for a new inbox, from its domain: you@gmail.com becomes gmail."""
    label = address.rpartition("@")[2].lower().split(".")[0]
    base = re.sub(r"[^a-z0-9]+", "-", label).strip("-")[:24] or "mail"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


@dataclass
class Io:
    """Where `connect` asks and stores: the terminal and the keyring, unless a test says."""

    ask: Callable[[str], str] = input
    ask_hidden: Callable[[str], str] = getpass.getpass
    say: Callable[[str], None] = print
    store: Callable[[str, str], None] = secrets.store
    lookup: Callable[[str], str | None] = secrets.lookup
    signed_in: Callable[[Config], datetime | None] = microsoft.status
    sign_in: Callable[[Config], datetime | None] = microsoft.sign_in

    def hidden(self, what: str, name: str) -> str:
        held = "; one is stored" if self.lookup(name) else ""
        return self.ask_hidden(f"  {what} (not shown{held}): ")

    def keep(self, name: str, value: str) -> None:
        self.store(name, value)
        self.say("  stored")


def connect(path: Path, data_dir: Path, io: Io) -> Config:
    """Ask for the address and login of each outside source: logins go to the keyring,
    addresses to the config. Enter skips a question and keeps what is already there."""
    cfg = load_config(path, data_dir)
    io.say("Enter skips a question and keeps what is already there.")

    io.say(
        "\nCalendar: Google Calendar > Settings > your calendar > Integrate calendar >"
        " Secret address in iCal format."
    )
    address = io.hidden("secret address", "calendar").strip()
    if address.startswith("https://"):
        io.keep("calendar", address)
    elif address:
        io.say("  skipped: the address starts with https://")

    io.say(
        "\nMail: Gmail and Google Workspace inboxes, each with an app password from"
        " https://myaccount.google.com/apppasswords. Only headers are read."
    )
    for account in cfg.mail_accounts:
        name = mail.secret_name(account)
        password = "".join(io.hidden(f"app password of {account.address}", name).split())
        if password:
            io.keep(name, password)
    while address := io.ask("  another inbox, its address (Enter when done): ").strip():
        if "@" not in address:
            io.say("  not a mail address")
            continue
        if address.lower() in {a.address.lower() for a in cfg.mail_accounts}:
            io.say("  already added")
            continue
        password = "".join(io.ask_hidden(f"  app password of {address} (not shown): ").split())
        if not password:
            io.say("  skipped: no app password")
            continue
        name = mail_name(address, {a.name for a in cfg.mail_accounts})
        entry = f"[[mail_accounts]]\nname = {_quoted(name)}\naddress = {_quoted(address)}\n"
        try:
            cfg = add_to_config(path, data_dir, entry)
        except ConfigError as exc:
            io.say(f"  skipped: {exc}")
            continue
        account = next(a for a in cfg.mail_accounts if a.name == name)
        io.keep(mail.secret_name(account), password)

    io.say("\ni4: your school login, for announced tests and new grades.")
    if cfg.i4_user is None:
        url = io.ask("  your school's i4 address, like https://i4.example.cz/: ").strip()
        while url and (user := io.ask("  username, like novak.ja21: ").strip()):
            entry = f"[i4]\nuser = {_quoted(user)}\nurl = {_quoted(url)}\n"
            try:
                cfg = add_to_config(path, data_dir, entry)
                break
            except ConfigError as exc:
                io.say(f"  {exc}")
                if "i4.url" in str(exc):
                    break
    if cfg.i4_user:
        password = io.hidden(f"password of {cfg.i4_user}", i4.SECRET)
        if password:
            io.keep(i4.SECRET, password)

    io.say("\nTeams: the school Microsoft sign-in, kept in a private browser profile.")
    if io.signed_in(cfg) is not None:
        io.say("  already signed in")
    elif io.ask("  open the sign-in window now? [Y/n] ").strip().lower() in ("", "y", "yes"):
        io.say(f"  {SIGN_IN_STEPS}")
        signed = io.sign_in(cfg) is not None
        io.say("  signed in" if signed else "  not signed in: `overview microsoft signin` later")
    return cfg


def cmd_connect(args: argparse.Namespace) -> int:
    try:
        connect(default_config_path(), default_data_dir(), Io())
    except (ConfigError, secrets.SecretError) as exc:
        print(f"connect: {exc}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nconnect: stopped; what was stored so far stays", file=sys.stderr)
        return 1
    print("\nReading every source once to check the logins:", flush=True)
    collect = [sys.executable, "-m", "overview.cli", "collect", "--all"]
    return subprocess.run(collect, check=False).returncode


def register(sub: argparse._SubParsersAction) -> None:
    sub.add_parser(
        "connect", help="ask for every outside login in one go, then read each source once"
    ).set_defaults(func=cmd_connect)
    secret = sub.add_parser("secret", help="logins and private addresses, kept in the keyring")
    secret_sub = secret.add_subparsers(dest="secret_command", required=True)
    put = secret_sub.add_parser("set", help="store a secret; the value is read from stdin")
    put.add_argument("name")
    put.set_defaults(func=cmd_secret_set)
    drop = secret_sub.add_parser("forget", help="remove a secret from the keyring")
    drop.add_argument("name")
    drop.set_defaults(func=cmd_secret_forget)
    secret_sub.add_parser(
        "list", help="which secrets the config needs, and which are stored"
    ).set_defaults(func=cmd_secret_list)
    school = sub.add_parser("microsoft", help="the school Microsoft 365 sign-in, for Teams")
    school_sub = school.add_subparsers(dest="microsoft_command", required=True)
    school_sub.add_parser(
        "signin", help="open a window to sign in once; the browser profile keeps it"
    ).set_defaults(func=cmd_microsoft_signin)
    school_sub.add_parser("status", help="whether the kept sign-in is still there").set_defaults(
        func=cmd_microsoft_status
    )
