# Talking to the service while it runs (decision OR13): one JSON line in, one JSON line back, over a socket that is a file
# on this machine. The `skuld` command uses it; later a web interface or an agent can use the same.
#   {"do": "run", "target": "canterbury", "pipeline": "check"}   ->   {"ok": true, "job": {...}, "place": 1, ...}
#   the same with "test": true: a test run, that stays out of the store
#   {"do": "move", "job": 12, "place": 1}                        ->   {"ok": false, "error": "there is no job 12"}
# Who can reach it is decided by the file: it's in a folder only this user can open, and it's readable by this user alone.
from Skuld.SkuldService import SkuldService
import asyncio
import json
import os
import pathlib
import socket

SOCKET_NAME = "skuld.sock"
LONGEST_REQUEST = 64 * 1024
PATIENCE = 10.0         # seconds the command waits for an answer

# what can be asked: the name -> the service's method, and what it needs to know (name: type)
REQUESTS = {
    "status": ("status", {}),
    "watch": ("watch", {}),
    "run": ("start_by_hand", {"target": str, "pipeline": str, "test": bool}),
    "cancel": ("cancel", {"job": int}),
    "move": ("move", {"job": int, "place": int}),
    "pause": ("pause", {}),
    "resume": ("resume", {}),
}
LEFT_OUT = {"test": False}      # what may be left out of a request, and what that means
IN_WORDS = {int: "a whole number", str: "a name", bool: "true or false"}


class NotRunning(Exception):
    """The service isn't there to talk to."""


def socket_path(db_path: str | pathlib.Path) -> pathlib.Path:
    # the folder the system keeps for this user while logged in; without one, next to Skuld's database
    folder = os.environ.get("XDG_RUNTIME_DIR")
    return pathlib.Path(folder or pathlib.Path(db_path).parent) / SOCKET_NAME


def answer(service: SkuldService, line: bytes) -> dict:
    try:
        request = json.loads(line)
        method, needs = REQUESTS[request["do"]]
    except (ValueError, TypeError, KeyError):
        return {"ok": False, "error": f"not something Skuld can do; it knows {', '.join(REQUESTS)}"}
    values = [request.get(name, LEFT_OUT.get(name)) for name in needs]
    for (name, kind), value in zip(needs.items(), values):
        if type(value) is not kind:         # not isinstance: to Python, true is a whole number too
            return {"ok": False, "error": f"{request['do']} needs {name} ({IN_WORDS[kind]})"}
    try:
        return {"ok": True} | getattr(service, method)(*values)
    except ValueError as error:
        return {"ok": False, "error": str(error)}


async def listen(service: SkuldService, path: pathlib.Path) -> asyncio.Server:
    async def talk(reader, writer):
        try:
            async for line in reader:
                writer.write((json.dumps(answer(service, line)) + "\n").encode())
                await writer.drain()
        except (ConnectionError, ValueError):       # gone, or a line longer than LONGEST_REQUEST
            pass
        finally:
            writer.close()
    # a socket left by a service that was killed is no problem: asyncio takes its place
    before = os.umask(0o177)    # readable and writable by this user alone, from the moment it exists
    try:
        return await asyncio.start_unix_server(talk, path=path, limit=LONGEST_REQUEST)
    finally:
        os.umask(before)


def ask(path: pathlib.Path, do: str, **values) -> dict:
    # for the command: one request, its answer. A refusal is a ValueError with the service's words
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(PATIENCE)
        try:
            connection.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError):
            raise NotRunning("the service isn't running (`skuld service` starts it)") from None
        connection.sendall((json.dumps({"do": do} | values) + "\n").encode())
        with connection.makefile("rb") as reader:
            line = reader.readline()
    if not line:
        raise NotRunning("the service ended before it answered")
    reply = json.loads(line)
    if not reply.pop("ok"):
        raise ValueError(reply["error"])
    return reply
