from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from simpleworkflow.cli import main
from simpleworkflow.controller import ControllerLock, describe


def workflow(tmp_path: Path, *, fail: bool = False) -> Path:
    import yaml
    path = tmp_path / 'workflow.yaml'
    path.write_text(yaml.safe_dump({
        'workflow': {'name': 'detached'},
        'tasks': [{'name': 'slow', 'cwd': str(tmp_path), 'argv': [sys.executable, '-c',
            'import time; from pathlib import Path; time.sleep(1); '
            + ('raise SystemExit(3)' if fail else "Path('done').write_text('ok')")]}],
    }))
    return path


def wait_finished(path: Path) -> dict:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if path.exists():
            data = json.loads(path.read_text())
            if data['status'] != 'RUNNING':
                return data
        time.sleep(.05)
    raise AssertionError('detached worker did not finish')


def test_survives_launching_session_and_can_be_observed(tmp_path: Path) -> None:
    path = workflow(tmp_path)
    # Keep launcher alive after run returns, then kill its entire session.
    script = ('from simpleworkflow.cli import main; import time; '
              f'main(["run", {str(path)!r}, "--detach"]); '
              'print("READY", flush=True); time.sleep(60)')
    launcher = subprocess.Popen([sys.executable, '-u', '-c', script],
                                stdout=subprocess.PIPE, text=True, start_new_session=True)
    try:
        assert launcher.stdout is not None
        while 'READY' not in launcher.stdout.readline():
            assert launcher.poll() is None
        state = tmp_path / '.simpleworkflow'
        data = json.loads((state / 'controller.json').read_text())
        assert os.getsid(data['pid']) != os.getsid(launcher.pid)
        os.killpg(launcher.pid, signal.SIGHUP)
        launcher.wait(timeout=5)
        # Observe from an unrelated directory while the task is still active.
        observed = subprocess.run([sys.executable, '-m', 'simpleworkflow.cli',
                                   'status', str(path)], cwd='/tmp', capture_output=True,
                                  text=True, timeout=5)
        assert observed.returncode == 0, observed.stderr
        assert 'Controller:' in observed.stdout
        assert wait_finished(state / 'controller.json')['status'] == 'SUCCESS'
        assert (tmp_path / 'done').read_text() == 'ok'
    finally:
        if launcher.poll() is None:
            os.killpg(launcher.pid, signal.SIGKILL)
            launcher.wait()


def test_rejects_duplicate_attached_and_detached_runs(tmp_path: Path) -> None:
    path = workflow(tmp_path)
    with ControllerLock(tmp_path / '.simpleworkflow'):
        assert main(['run', str(path), '--detach']) == 2
        assert main(['run', str(path), '--ui', 'plain']) == 2
    assert not (tmp_path / 'done').exists()


def test_worker_failure_persists_exit_code(tmp_path: Path) -> None:
    path = workflow(tmp_path, fail=True)
    assert main(['run', str(path), '--detach']) == 0
    data = wait_finished(tmp_path / '.simpleworkflow/controller.json')
    assert data['status'] == 'FAILED'
    assert data['exit_code'] != 0


def test_rejects_incompatible_options_without_creating_state(tmp_path: Path) -> None:
    path = workflow(tmp_path)
    assert main(['run', str(path), '--detach', '--dry-run']) == 2
    assert main(['run', str(path), '--detach', '--ui', 'tui']) == 2
    assert not (tmp_path / '.simpleworkflow').exists()


def test_remote_stale_heartbeat_is_not_reported_as_running(tmp_path: Path) -> None:
    (tmp_path / 'controller.json').write_text(json.dumps({
        'status': 'RUNNING', 'heartbeat': 0, 'host': 'other-login', 'pid': 123, 'log': 'log',
    }))
    assert 'UNRESPONSIVE' in describe(tmp_path)


def test_actual_terminal_closure_does_not_stop_worker(tmp_path: Path) -> None:
    import pty
    path = workflow(tmp_path)
    pid, terminal = pty.fork()
    if pid == 0:
        script = (
            'from simpleworkflow.cli import main; import time; '
            f'code = main(["run", {str(path)!r}, "--detach"]); '
            'print(f"TERMINAL_READY:{code}", flush=True); time.sleep(30)'
        )
        os.execv(sys.executable, [sys.executable, '-u', '-c', script])
    try:
        output = b''
        import select
        deadline = time.monotonic() + 10
        while b'TERMINAL_READY:0' not in output:
            assert time.monotonic() < deadline, output
            if select.select([terminal], [], [], .1)[0]:
                output += os.read(terminal, 4096)
        os.close(terminal)
        terminal = -1
        assert wait_finished(tmp_path / '.simpleworkflow/controller.json')['status'] == 'SUCCESS'
        assert (tmp_path / 'done').exists()
    finally:
        if terminal >= 0:
            os.close(terminal)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)


def test_monitor_closes_while_detached_worker_continues(tmp_path: Path) -> None:
    import asyncio

    from simpleworkflow.config import load_workflow
    from simpleworkflow.tui import WorkflowTui

    path = workflow(tmp_path)
    path.write_text(path.read_text().replace('time.sleep(1)', 'time.sleep(3)'))
    assert main(['run', str(path), '--detach']) == 0
    workdir = tmp_path / '.simpleworkflow'
    app = WorkflowTui(config=load_workflow(path), workflow_path=path,
                      workdir=workdir, refresh_seconds=1)

    async def observe() -> None:
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            from textual.widgets import Static
            assert 'RUNNING' in app.query_one('#summary', Static).tooltip
            await pilot.press('q')

    asyncio.run(observe())
    assert wait_finished(workdir / 'controller.json')['status'] == 'SUCCESS'
    assert (tmp_path / 'done').exists()


def test_controller_metadata_disappears_during_observation(tmp_path: Path) -> None:
    from unittest.mock import patch

    path = tmp_path / "controller.json"
    path.write_text("{}")
    with patch.object(Path, "read_text", side_effect=FileNotFoundError):
        assert describe(tmp_path) is None
