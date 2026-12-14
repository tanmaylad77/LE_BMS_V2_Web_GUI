"""Local OS-owner account management; passwords are prompted, never command arguments."""
import argparse
import getpass
import json
from datetime import datetime, timezone
from pathlib import Path
from dataclasses import asdict
from bms_gui_backend.rx_mirror import MirrorConfig
from bms_gui_backend.discovery import validate_bench_config
from .security import AuthStore, ROLES, Settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create-admin", "create-user", "passwd", "role", "enable", "disable", "list", "bench-usb", "create-reader", "revoke-reader", "list-readers", "rx-mirror", "serial-events"])
    parser.add_argument("name", nargs="?")
    parser.add_argument("--role", choices=ROLES)
    parser.add_argument("--allow-short-local-password", action="store_true",
                        help="Permit an 8–11 character password for this loopback-only account.")
    parser.add_argument("--tcp", type=int, nargs="?", const=8766, metavar="PORT", help="Enable local TCP RX (default 8766).")
    parser.add_argument("--pty", action="store_true", help="Enable the LE_BMS_COM PTY on POSIX.")
    parser.add_argument("--com-pair", nargs=2, metavar=("WRITER", "READER"), help="Use a verified Windows com0com pair.")
    parser.add_argument("--off", action="store_true", help="Disable all mirror outputs.")
    args = parser.parse_args()
    mirror_options = args.tcp is not None or args.pty or args.com_pair is not None
    if (mirror_options or args.off) and args.action != "rx-mirror":
        parser.error("Mirror options require rx-mirror.")
    if args.allow_short_local_password and args.action not in {"create-user", "create-admin", "passwd"}:
        parser.error("The local password exception applies only when setting a password.")
    store = AuthStore(Settings.from_env())
    store.initialize()
    if args.action == "serial-events":
        for row in store.serial_events():
            print(json.dumps({"utc": datetime.fromtimestamp(row["at"], timezone.utc).isoformat(),
                              "event": row["event"], **json.loads(row["detail"])}))
        return
    if args.action == "rx-mirror":
        if args.name or args.role or (args.off and mirror_options):
            parser.error("Use rx-mirror with output options, --off, or no options to inspect.")
        if not mirror_options and not args.off:
            print(store.metadata("rx-mirror") or "{}")
            return
        writer, reader = args.com_pair or (None, None)
        config = MirrorConfig(args.tcp, args.pty, writer and writer.upper(), reader and reader.upper())
        try:
            config.validate()
        except ValueError as exc:
            parser.error(str(exc))
        store.metadata("rx-mirror", json.dumps(asdict(config)))
        print("RX mirror configuration saved. Takes effect at the next dashboard service start.")
        return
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
