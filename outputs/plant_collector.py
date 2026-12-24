"""Continuously archive PLC batches and WinCC history in local SQLite."""

import argparse
import asyncio
import csv
import logging
import os
import sqlite3
from decimal import InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from asyncua import ua

from batch_history_store import save_batches
from opcua_batch_check import (
    add_connection_args,
    find_batch_nodes,
    make_batch_client,
    prompt_for_password,
    read_connected_snapshot,
)
from wincc_history_import import import_history


LOGGER = logging.getLogger("plant")
LOG_PATTERNS = ("PlantAlarmLog*.csv", "PlantContextLog*.csv", "PlantTrendLog*.csv")
ACCESS_ERRORS = (
    ua.uaerrors.BadIdentityTokenInvalid,
    ua.uaerrors.BadIdentityTokenRejected,
    ua.uaerrors.BadUserAccessDenied,
    ua.uaerrors.BadCertificateUntrusted,
    ua.uaerrors.BadCertificateInvalid,
    ua.uaerrors.BadSecurityChecksFailed,
    ua.uaerrors.BadSecurityPolicyRejected,
    ua.uaerrors.BadSecurityModeRejected,
)


async def collect_batches(args, password):
    key = args.identity_dir / "python-batch-reader-key.pem"
    certificate = args.identity_dir / "python-batch-reader.der"
    retry = args.interval
    first_import = True
    while True:
        try:
            client = await make_batch_client(args, key, certificate, password)
            client.session_timeout = 30_000
            async with client:
                nodes = await find_batch_nodes(client)
                LOGGER.info("PLC connected as %s", args.user)
                retry = args.interval
                while True:
                    _, records = await read_connected_snapshot(client, nodes)
                    try:
                        seen, added, total = await asyncio.to_thread(
                            save_batches, args.database, args.source_id, records
                        )
                    except sqlite3.Error as error:
                        LOGGER.warning("PLC snapshot could not be saved. Will retry. %s", error)
                    else:
                        if first_import or added:
                            LOGGER.info("PLC batches: %s available, %s new, %s archived", seen, added, total)
                        first_import = False
                    await asyncio.sleep(args.interval)
        except ACCESS_ERRORS as error:
            LOGGER.error("PLC access was rejected. Check the reader password and certificate trust, then restart: %s", type(error).__name__)
            return
        except ValueError as error:
            LOGGER.error("PLC sync paused. Check the batch interface or certificate configuration: %s", error)
            return
        except (OSError, ua.UaError) as error:
            LOGGER.warning("PLC unavailable (%s). Retrying in %g s.", type(error).__name__, retry)
        await asyncio.sleep(retry)
        retry = min(retry * 2, 30.0)


def wincc_signature(folder):
    signature = []
    for pattern in LOG_PATTERNS:
        files = sorted(folder.glob(pattern))
        if not files:
            raise FileNotFoundError(f"Waiting for {pattern} in {folder}")
        for path in files:
            stat = path.stat()
            signature.append((path, stat.st_size, stat.st_mtime_ns))
    return tuple(signature)


async def collect_wincc(args, zone):
    previous = None
    last_error = None
    while True:
        try:
            signature = wincc_signature(args.log_folder)
            if signature != previous:
                _, alarms, _, trends = await asyncio.to_thread(
                    import_history, args.log_folder, args.database, args.source_id, zone
                )
                if previous is None or alarms or trends:
                    LOGGER.info("WinCC: %s alarms and %s trend samples added or updated", alarms, trends)
                previous = signature
            last_error = None
        except (OSError, ValueError, InvalidOperation, sqlite3.Error, csv.Error) as error:
            detail = str(error)
            if detail != last_error:
                LOGGER.warning("WinCC import will retry: %s", detail)
                last_error = detail
        await asyncio.sleep(args.interval)


async def collect(args, zone, password):
    await asyncio.gather(collect_batches(args, password), collect_wincc(args, zone))


def main():
    app_data = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MixingFillingPlant"
    parser = argparse.ArgumentParser(description=__doc__)
    add_connection_args(parser)
    parser.add_argument("--identity-dir", type=Path, default=app_data / "opcua")
    parser.add_argument("--log-folder", type=Path, default=app_data / "logs")
    parser.add_argument("--database", type=Path, default=app_data / "plant_history.db")
    parser.add_argument("--source-id", default="PLC_MixingFilling")
    parser.add_argument("--timezone", default="Asia/Riyadh", help="Time zone of the WinCC Runtime PC.")
    parser.add_argument("--interval", type=int, choices=range(1, 31), default=5, metavar="SECONDS")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    LOGGER.setLevel(logging.INFO)
    try:
        zone = ZoneInfo(args.timezone)
        if not args.server_cert.is_file():
            raise ValueError(f"PLC server certificate missing: {args.server_cert}")
        for name in ("python-batch-reader-key.pem", "python-batch-reader.der"):
            if not (args.identity_dir / name).is_file():
                raise ValueError(f"Client identity file missing: {args.identity_dir / name}")
        password = prompt_for_password(args.user)
        LOGGER.info("Automatic sync every %s s into %s. Press Ctrl+C to stop.", args.interval, args.database)
        asyncio.run(collect(args, zone, password))
    except KeyboardInterrupt:
        LOGGER.info("Collector stopped.")
    except (OSError, ValueError, ZoneInfoNotFoundError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
