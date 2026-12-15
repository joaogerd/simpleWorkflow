"""Native detached controller lifecycle (POSIX, no shell or external daemon)."""
from __future__ import annotations

import json
import os
import select
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .locking import WorkflowLock


class ControllerLock(WorkflowLock):
    """Hold ownership across initialization and every cycle, including gaps."""

    def __init__(self, workdir: Path) -> None:
        super().__init__(workdir, "controller")
        self.path = workdir / "controller.lock"


def _write(path: Path, data: dict[str, Any]) -> None:
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def describe(workdir: Path) -> str | None:
    path = workdir / "controller.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        # An attached run may remove metadata while a monitor is observing it.
        return None
    status = data["status"]
    if status == "RUNNING" and time.time() - data["heartbeat"] > 15:
        status = "UNRESPONSIVE (heartbeat stale; verify host/jobs before restarting)"
    return (f"Controller: {status} · host={data['host']} · pid={data['pid']} "
            f"· log={data['log']}")


def launch(args: Any, workdir: Path) -> dict[str, Any]:
    """Return only after the worker owns the controller lock and publishes state."""
    if os.name != "posix":
        raise RuntimeError("--detach currently requires POSIX")
    workdir.mkdir(parents=True, exist_ok=True)
    read_fd, write_fd = os.pipe()
    log_path = workdir / "controller.log"
    try:
        with log_path.open("ab", buffering=0) as log:
            process = subprocess.Popen(
                [sys.executable, "-u", "-m", "simpleworkflow.controller",
                 str(write_fd), json.dumps(vars(args)), str(workdir)],
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True, close_fds=True, pass_fds=(write_fd,),
            )
    finally:
        os.close(write_fd)
    try:
        ready, _, _ = select.select([read_fd], [], [], 30)
        if not ready:
            # The worker must not start science after an unconfirmed launch.
            process.terminate()
            process.wait(timeout=10)
            raise RuntimeError(f"Controller startup timed out; inspect {log_path}")
        response = os.read(read_fd, 65536)
    finally:
        os.close(read_fd)
    if not response:
        raise RuntimeError(f"Controller exited before startup; inspect {log_path}")
    message = json.loads(response)
    if "error" in message:
        process.wait(timeout=10)
        raise RuntimeError(message["error"])
    return message


def serve(args: Any, workdir: Path, notify: Callable[[dict[str, Any]], None]) -> int:
    from .cli import _run_plain
    from .config import load_workflow
    from .console import TerminalReporter

    with ControllerLock(workdir):
        config = load_workflow(args.workflow)
        data = {"pid": os.getpid(), "host": socket.gethostname(),
                "workflow": str(Path(args.workflow).resolve()),
                "log": str(workdir / "controller.log"), "status": "RUNNING",
                "started": time.time(), "heartbeat": time.time()}
        path = workdir / "controller.json"
        _write(path, data)
        stop = threading.Event()

        def heartbeat() -> None:
            while not stop.wait(2):
                data["heartbeat"] = time.time()
                _write(path, data)

        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        result = 1
        try:
            notify(data)
            result = _run_plain(config, args, TerminalReporter(color="never"))
            return result
        finally:
            stop.set()
            thread.join()
            data.update(status="SUCCESS" if result == 0 else "FAILED",
                        exit_code=result, finished=time.time(), heartbeat=time.time())
            _write(path, data)


def main() -> int:
    import argparse
    fd = int(sys.argv[1])
    notified = False

    def notify(data: dict[str, Any]) -> None:
        nonlocal notified
        os.write(fd, json.dumps(data).encode())
        os.close(fd)
        notified = True

    try:
        return serve(argparse.Namespace(**json.loads(sys.argv[2])), Path(sys.argv[3]), notify)
    except BaseException as error:
        if not notified:
            notify({"error": str(error)})
        raise


if __name__ == "__main__":
    raise SystemExit(main())
