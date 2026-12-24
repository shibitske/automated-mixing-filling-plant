"""Create a client identity, read a saved PLC batch, or archive the batch history."""

import argparse
import asyncio
import json
import os
import socket
import sqlite3
import sys
from dataclasses import asdict, is_dataclass
from getpass import getpass
from pathlib import Path

from asyncua import Client, ua
from asyncua.crypto.cert_gen import setup_self_signed_certificate
from asyncua.crypto.security_policies import SecurityPolicyBasic256Sha256
from asyncua.crypto.validator import CertificateValidator, CertificateValidatorOptions
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import ExtendedKeyUsageOID

from batch_history_store import save_batches


APPLICATION_URI = "urn:mixing-filling-plant:opcua-batch-reader"
INTERFACE_NAME = "BatchHistoryRead"
ENDPOINT = "opc.tcp://192.168.0.1:4840"


async def init_identity(key_path, cert_path):
    if key_path.exists() != cert_path.exists():
        raise ValueError("The client identity is incomplete. Restore the missing file before continuing.")
    if cert_path.exists():
        print(f"Existing public client certificate: {cert_path}")
        return

    key_path.parent.mkdir(parents=True, exist_ok=True)
    await setup_self_signed_certificate(
        key_path,
        cert_path,
        APPLICATION_URI,
        socket.gethostname(),
        [ExtendedKeyUsageOID.CLIENT_AUTH],
        {"commonName": "Mixing Filling Plant Python Batch Reader"},
    )
    print(f"Public client certificate to import into TIA: {cert_path}")


async def find_interface(client):
    parents = [client.nodes.objects]
    seen = {client.nodes.objects.nodeid}
    for _ in range(4):
        next_level = []
        for parent in parents:
            for child in await parent.get_children_descriptions(nodeclassmask=ua.NodeClass.Object):
                if child.BrowseName.Name == INTERFACE_NAME:
                    return client.get_node(child.NodeId)
                if child.NodeId not in seen:
                    seen.add(child.NodeId)
                    next_level.append(client.get_node(child.NodeId))
        if not next_level:
            break
        parents = next_level
    raise ValueError(f"Could not find {INTERFACE_NAME} under Objects in the PLC server.")


def read_certificate(path):
    contents = path.read_bytes()
    if contents.lstrip().startswith(b"-----BEGIN CERTIFICATE-----"):
        return x509.load_pem_x509_certificate(contents)
    return x509.load_der_x509_certificate(contents)


async def make_batch_client(args, key_path, cert_path, password):
    if not (key_path.is_file() and cert_path.is_file()):
        raise ValueError("Run init-cert and add its public certificate to the PLC's Trusted clients first.")
    server_certificate = read_certificate(args.server_cert)
    client = Client(args.endpoint, timeout=10)
    client.application_uri = APPLICATION_URI
    await client.set_security(
        SecurityPolicyBasic256Sha256,
        certificate=str(cert_path),
        private_key=str(key_path),
        server_certificate=server_certificate.public_bytes(Encoding.DER),
        mode=ua.MessageSecurityMode.SignAndEncrypt,
    )
    client.certificate_validator = CertificateValidator(
        CertificateValidatorOptions.EXT_VALIDATION | CertificateValidatorOptions.PEER_SERVER
    )
    client.set_user(args.user)
    client.set_password(password)
    return client


async def find_batch_nodes(client):
    interface = await find_interface(client)
    variables = {}
    for child in await interface.get_children():
        name = (await child.read_browse_name()).Name
        variables[name] = child
    if not {"LastSavedSlot", "Records"} <= variables.keys():
        raise ValueError(f"{INTERFACE_NAME} must publish LastSavedSlot and Records.")
    await client.load_data_type_definitions()
    return variables["LastSavedSlot"], variables["Records"]


async def read_connected_snapshot(client, nodes):
    slot, records = await client.read_values(nodes)
    if slot == 0:
        return slot, []
    if not isinstance(records, (list, tuple)) or not 1 <= slot <= len(records):
        raise ValueError("LastSavedSlot does not point to an entry in Records.")
    if not all(is_dataclass(record) for record in records):
        raise ValueError("The PLC returned a batch record, but its OPC UA type was not decoded.")
    return slot, [asdict(record) for record in records]


def prompt_for_password(user):
    if not sys.stdin.isatty():
        raise ValueError("Open an interactive terminal to enter the PLC password.")
    password = getpass(f"PLC password for {user}: ")
    if not password:
        raise ValueError("The PLC password cannot be blank.")
    return password


async def read_batch_snapshot(args, key_path, cert_path):
    client = await make_batch_client(args, key_path, cert_path, prompt_for_password(args.user))
    async with client:
        return await read_connected_snapshot(client, await find_batch_nodes(client))


def add_connection_args(command):
    command.add_argument(
        "--server-cert", type=Path, required=True,
        help="Public OPC UA server certificate exported from TIA.",
    )
    command.add_argument("--endpoint", default=ENDPOINT)
    command.add_argument("--user", default="reader")


def main():
    app_data = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MixingFillingPlant"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--identity-dir", type=Path, default=app_data / "opcua"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-cert", help="Create the public certificate for TIA and its local private key.")
    add_connection_args(commands.add_parser("read", help="Read the latest saved batch over OPC UA."))
    sync = commands.add_parser("sync-batches", help="Archive the saved PLC batches in SQLite.")
    add_connection_args(sync)
    sync.add_argument("--database", type=Path, default=app_data / "plant_history.db")
    sync.add_argument("--source-id", default="PLC_MixingFilling")
    args = parser.parse_args()
    key_path = args.identity_dir / "python-batch-reader-key.pem"
    cert_path = args.identity_dir / "python-batch-reader.der"

    try:
        if args.command == "init-cert":
            asyncio.run(init_identity(key_path, cert_path))
            return
        slot, records = asyncio.run(read_batch_snapshot(args, key_path, cert_path))
        print(f"LastSavedSlot = {slot}")
        if args.command == "sync-batches":
            seen, added, total = save_batches(args.database, args.source_id, records)
            print(f"PLC records: {seen} | New: {added} | Archived for {args.source_id}: {total}")
            print(f"SQLite database: {args.database}")
        elif records:
            print(json.dumps(records[slot - 1], default=str, indent=2))
        else:
            print("The PLC has no saved batch yet.")
    except (OSError, ValueError, sqlite3.Error, ua.UaError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
