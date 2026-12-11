"""Local OS-owner account management; passwords are prompted, never command arguments."""
import argparse
import getpass
import json
from pathlib import Path
from bms_gui_backend.discovery import validate_bench_config
from .security import AuthStore, ROLES, Settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create-admin", "create-user", "passwd", "role", "enable", "disable", "list", "bench-usb", "create-reader", "revoke-reader", "list-readers"])
    parser.add_argument("name", nargs="?")
    parser.add_argument("--role", choices=ROLES)
    parser.add_argument("--allow-short-local-password", action="store_true",
                        help="Permit an 8–11 character password for this loopback-only account.")
    args = parser.parse_args()
    if args.allow_short_local_password and args.action not in {"create-user", "create-admin", "passwd"}:
        parser.error("The local password exception applies only when setting a password.")
    store = AuthStore(Settings.from_env())
    store.initialize()
    if args.action == "list-readers":
        for reader in store.readers():
            print(reader['name'], 'enabled' if reader['enabled'] else 'revoked')
        return
    if args.action in {"create-reader", "revoke-reader"}:
        if not args.name:
            parser.error("A reader name is required.")
        if args.action == "create-reader":
            try:
                token = store.create_reader(args.name)
            except ValueError as exc:
                parser.error(str(exc))
            print(token)  # One-time OS-owner delivery; never stored or audited in plaintext.
        else:
            store.revoke_reader(args.name)
            print("Read-only credential revoked.")
        return
    if args.action == "bench-usb":
        if not args.name:
            parser.error("Provide a private JSON configuration file path.")
        try:
            expected = validate_bench_config(json.loads(Path(args.name).expanduser().read_text()))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        store.metadata('bench-usb', json.dumps(expected, sort_keys=True))
        print("Private bench USB expectations updated; no devices were opened.")
        return
    if args.action == "list":
        for user in store.users():
            print(user["name"], user["role"], "enabled" if user["enabled"] else "disabled")
        return
    if not args.name:
        parser.error("A username is required.")
    if args.action in {"create-admin", "create-user", "passwd"}:
        if args.action.startswith("create") and any(user["name"] == args.name for user in store.users()):
            parser.error("Account exists; use passwd or role.")
        if args.action == "passwd" and not any(user["name"] == args.name for user in store.users()):
            parser.error("Unknown account.")
        password = getpass.getpass(f"New password ({8 if args.allow_short_local_password else 12}–128 characters): ")
        if password != getpass.getpass("Repeat password: "):
            parser.error("Passwords differ.")
        store.manage_user(args.name, password=password, role="admin" if args.action == "create-admin" else args.role or ("viewer" if args.action == "create-user" else None), recover=args.action == "passwd", allow_short_local=args.allow_short_local_password)
    elif args.action == "role":
        if not args.role:
            parser.error("--role is required.")
        store.manage_user(args.name, role=args.role)
    else:
        store.manage_user(args.name, enabled=args.action == 'enable')
    print("Account updated; affected sessions revoked.")


if __name__ == "__main__":
    main()
