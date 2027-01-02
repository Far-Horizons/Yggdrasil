# Stands in for Huginn, Proteus and Charon in Skuld's tests: a process that takes the same arguments, sends events, and ends
# the way the test wants. FAKE_MODULES names a JSON file: {"Huginn": {"code": 0, "writes": {...}, ...}, ...}.
# What it was given is added to <that file>.calls, one JSON object per line.
import json
import os
import pathlib
import signal
import sys
import threading
import time


def value_of(flag):
    return sys.argv[sys.argv.index(flag) + 1] if flag in sys.argv else None


def send(event, **fields):
    print(json.dumps({"event": event} | fields), flush=True)


module, arguments = sys.argv[1], sys.argv[2:]
control = pathlib.Path(os.environ["FAKE_MODULES"])
wanted = json.loads(control.read_text()).get(module, {})
if arguments[:1] == ["update"]:          # nothing to do, unless the test says otherwise: [exit code, what it says, the list it writes]
    code, said, content = json.loads(control.read_text()).get(f"{module} update", [0, "nothing to do", None])
    if content is not None:
        pathlib.Path(value_of("--resolvers-path")).write_text(content)
    print(said)
    sys.exit(code)
if arguments[:1] == ["mark"]:            # says which copies a result covers, once it is in the store
    with open(f"{control}.calls", "a") as calls:
        calls.write(json.dumps({"module": module, "arguments": arguments, "there": pathlib.Path(arguments[-1]).is_file()}) + "\n")
    sys.exit(json.loads(control.read_text()).get(f"{module} mark", 0))
known = value_of("--known") or (arguments[0] if module == "Proteus" else None)
call = {"module": module, "arguments": arguments, "settings": json.loads(pathlib.Path(value_of("-c")).read_text()),
        "known": pathlib.Path(known).read_text().split() if known else None,
        "collected": pathlib.Path(value_of("--collected")).read_text().split() if value_of("--collected") else None,
        "words": pathlib.Path(value_of("--words-path")).read_text().split() if value_of("--words-path") else None,
        "previous": json.loads(pathlib.Path(value_of("--previous")).read_text()) if value_of("--previous") else None,
        "input": json.loads(pathlib.Path(arguments[0]).read_text()) if module in ("Charon", "Muninn", "Kuebiko") else None}
with open(f"{control}.calls", "a") as calls:
    calls.write(json.dumps(call) + "\n")

if wanted.get("ignores_everything"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
send("start", format="events", format_version=1)
print("not an event", flush=True)
send("progress", phase="resolving", done=5, total=10)
code = wanted.get("code", 0)
if wanted.get("ignores_everything"):
    time.sleep(60)
if wanted.get("signs_of_life"):
    # goes on until it's told to stop. "stuck": the same number again and again; "slow": a little further every time
    told = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.readline(), told.set()), daemon=True).start()
    for turn in range(wanted.get("turns", 600)):
        send("progress", phase="resolving", done=turn if wanted["signs_of_life"] == "slow" else 5, total=1000, seconds=turn / 10)
        if told.wait(0.1):
            code = 130
            break
if wanted.get("runs_until_stopped"):
    line = sys.stdin.readline()
    call["told"] = json.loads(line) if line else "stdin closed"
    with open(f"{control}.calls", "a") as calls:
        calls.write(json.dumps(call) + "\n")
    code = 130
if "warning" in wanted:
    send("warning", text=wanted["warning"])
if "stderr" in wanted:
    print(wanted["stderr"], file=sys.stderr)
if "writes" in wanted:
    pathlib.Path(value_of("--resolved-path") or value_of("--output-path")).write_text(json.dumps(wanted["writes"]))
sys.exit(code)
