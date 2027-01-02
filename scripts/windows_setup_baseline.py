"""Trial only: record how the released setups behave, as the baseline for a changed setup."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

NAME = "Planets Console"
LOCAL = Path(os.environ["LOCALAPPDATA"])
APP = LOCAL / "Programs" / NAME
EXE = APP / f"{NAME}.exe"
PORT_FILE_NAME = "process-host.port"
DATA = LOCAL / NAME
SHA256 = {
    "0.1.11": "6bb2f395070746cb7dccb24de28c91f2209ac00423ffb92631d0894096a316b3",
    "0.1.12": "071c459eafb5493e1546e4d7e742a0513e9e8fb06189e40b65da41cefe934601",
}


def listing() -> dict[str, str]:
    return {
        path.relative_to(APP).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in APP.rglob("*")
        if path.is_file() and not path.name.startswith("unins")
    }


def install(setup: Path, logs: Path, label: str, *extra: str) -> int:
    started = time.monotonic()
    log = logs / f"baseline {label}.log"
    done = subprocess.run(
        [setup, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/LOG={log}", *extra], timeout=300
    )
    print(f"BASELINE {label}: exit code {done.returncode}, {time.monotonic() - started:.1f} s")
    for line in log.read_text("utf-8-sig", errors="replace").splitlines():
        lowered = line.lower()
        if any(
            word in lowered
            for word in (
                "in use",
                "shut",
                "abort",
                "roll",
                "restartmanager",
                "being used",
                "access is",
            )
        ):
            print("BASELINE    log:", line[:200])
    return done.returncode


def uninstall() -> None:
    subprocess.run([APP / "unins000.exe", "/VERYSILENT", "/SUPPRESSMSGBOXES"], check=True)
    for _ in range(600):
        if not EXE.exists() and not (APP / "unins000.exe").exists():
            break
        time.sleep(0.1)
    time.sleep(2)
    print("BASELINE uninstalled, folder left:", APP.exists())
    shutil.rmtree(APP, ignore_errors=True)


def health(process: subprocess.Popen) -> str:
    for _ in range(120):
        if process.poll() is not None:
            return f"exited with {process.returncode}"
        try:
            port = json.loads((DATA / PORT_FILE_NAME).read_text("utf-8"))["port"]
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as reply:
                return f"healthy ({reply.status})"
        except OSError, ValueError, KeyError:
            time.sleep(0.5)
    return "not healthy in 60 s"


def start() -> subprocess.Popen:
    (DATA / PORT_FILE_NAME).unlink(missing_ok=True)
    process = subprocess.Popen([EXE, "--no-browser"])
    print("BASELINE app started:", health(process))
    return process


def console_processes() -> int:
    done = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {NAME}.exe", "/NH"], capture_output=True, text=True
    )
    return done.stdout.count(f"{NAME}.exe")


def report_difference(label: str, before: dict[str, str], after: dict[str, str]) -> None:
    changed = [name for name in before.keys() & after.keys() if before[name] != after[name]]
    print(
        f"BASELINE {label}: removed {len(before.keys() - after.keys())},"
        f" added {len(after.keys() - before.keys())}, changed {len(changed)}"
    )


def main() -> None:
    downloads, logs = Path(sys.argv[1]), Path(sys.argv[2])
    logs.mkdir(parents=True, exist_ok=True)
    setups = {}
    for version, expected in SHA256.items():
        setup = downloads / f"Planets-Console-{version}-windows-x64-setup.exe"
        if hashlib.sha256(setup.read_bytes()).hexdigest() != expected:
            raise SystemExit(f"{setup} is not the released file")
        setups[version] = setup

    install(setups["0.1.11"], logs, "0.1.11 alone")
    alone_11 = listing()
    uninstall()
    install(setups["0.1.12"], logs, "0.1.12 alone")
    alone_12 = listing()

    for label, extra in (("closing the app", []), ("do not close", ["/NOCLOSEAPPLICATIONS"])):
        running = start()
        install(setups["0.1.12"], logs, f"0.1.12 over running 0.1.12, {label}", *extra)
        time.sleep(5)
        print(
            "BASELINE app closed:", running.poll() is not None, "now running:", console_processes()
        )
        report_difference(f"files after '{label}'", alone_12, listing())
        running.kill()
        running.wait()
        time.sleep(2)
    uninstall()

    install(setups["0.1.11"], logs, "0.1.11 again")
    running = start()
    install(
        setups["0.1.12"], logs, "0.1.12 over running 0.1.11, do not close", "/NOCLOSEAPPLICATIONS"
    )
    mixed = listing()
    only_12 = sum(
        mixed.get(name) == value != alone_11.get(name) for name, value in alone_12.items()
    )
    print(f"BASELINE files of 0.1.12 now in place that differ from 0.1.11: {only_12}")
    running.kill()
    running.wait()
    time.sleep(2)

    install(setups["0.1.12"], logs, "0.1.12 over closed 0.1.11")
    over = listing()
    left_over = sorted(over.keys() - alone_12.keys())
    print(f"BASELINE files: 0.1.11 has {len(alone_11)}, 0.1.12 has {len(alone_12)}")
    print(f"BASELINE files no longer shipped: {len(alone_11.keys() - alone_12.keys())}")
    print(f"BASELINE files left over after the update: {len(left_over)}")
    for name in left_over:
        print("BASELINE    left over:", name)
    print(
        "BASELINE files wrong after the update:", sum(over.get(n) != v for n, v in alone_12.items())
    )
    running = start()
    running.kill()
    running.wait()
    time.sleep(2)
    uninstall()


if __name__ == "__main__":
    main()
