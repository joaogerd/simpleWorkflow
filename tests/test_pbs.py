from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from simpleworkflow.engine import UNKNOWN_EXIT_CODE, WorkflowEngine
from simpleworkflow.pbs import PbsExecutor


def test_pbs_rejects_directive_injection() -> None:
    try:
        PbsExecutor({"queue": "normal\n#PBS -l walltime=999:00:00"})
    except ValueError as error:
        assert "safe" in str(error)
    else:
        raise AssertionError("unsafe PBS queue was accepted")


def _write_fake_qsub(path: Path) -> Path:
    path.write_text(
        """#!/usr/bin/env python3
import subprocess
import sys
from pathlib import Path

arguments = sys.argv[1:]
assert "-V" in arguments
script = Path(arguments[-1])
completed = subprocess.run(["bash", str(script)], check=False)
print("12345.fake")
raise SystemExit(completed.returncode)
""",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _write_fake_qstat(path: Path) -> Path:
    path.write_text(
        "#!/usr/bin/env python3\n"
        "print('job_state = F')\n"
        "print('Variable_List = PRIVATE_SETTING=not-for-log')\n"
        "print('Exit_status = 0')\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_pbs_executor_waits_for_job_and_records_rendered_script(tmp_path: Path) -> None:
    execution_dir = tmp_path / "execution"
    execution_dir.mkdir()
    workflow_path = tmp_path / "workflow.yaml"
    workflow_path.write_text("workflow: {name: pbs-test}\n", encoding="utf-8")
    qsub = _write_fake_qsub(tmp_path / "fake-qsub")
    qstat = _write_fake_qstat(tmp_path / "fake-qstat")

    config = {
        "workflow": {"name": "pbs-test"},
        "context": {
            "python": sys.executable,
            "cwd": str(execution_dir),
            "qsub": str(qsub),
            "qstat": str(qstat),
            "walltime": "00:05:00",
            "select": "1",
            "ncpus": "2",
            "mpiprocs": "2",
            "omp_threads": "1",
        },
        "tasks": [
            {
                "name": "analysis",
                "executor": "pbs",
                "argv": [
                    "{python}",
                    "-c",
                    "from pathlib import Path; Path('analysis.nc').write_text('ok')",
                ],
                "cwd": "{cwd}",
                "outputs": {"required": ["{cwd}/analysis.nc"]},
                "pbs": {
                    "qsub": "{qsub}",
                    "qstat": "{qstat}",
                    "poll_interval": 0.01,
                    "queue": "testq",
                    "walltime": "{walltime}",
                    "select": "{select}",
                    "ncpus": "{ncpus}",
                    "mpiprocs": "{mpiprocs}",
                    "omp_threads": "{omp_threads}",
                    "inherit_environment": True,
                    "block": True,
                },
            }
        ],
        "__simpleworkflow__": {
            "source_path": str(workflow_path),
            "source_dir": str(tmp_path),
        },
    }

    workdir = tmp_path / ".simpleworkflow"
    engine = WorkflowEngine(config, workdir=workdir)

    assert engine.run() == 0
    assert (execution_dir / "analysis.nc").read_text(encoding="utf-8") == "ok"

    attempt = next((workdir / "runs").glob("*/tasks/*/attempt-001"))
    script = attempt / "job.pbs"
    script_content = script.read_text(encoding="utf-8")
    assert "#PBS -q testq" in script_content
    assert "#PBS -l walltime=00:05:00" in script_content
    assert "#PBS -l select=1:ncpus=2:mpiprocs=2" in script_content
    assert "export OMP_NUM_THREADS=1" in script_content

    metadata = json.loads((attempt / "metadata.json").read_text(encoding="utf-8"))
    execution = metadata["execution"]
    assert execution["executor"] == "pbs"
    assert execution["wait_mode"] == "foreground-poll"
    assert execution["job_id"] == "12345.fake"
    assert "-W" not in execution["qsub_argv"]
    assert (attempt / "scheduler.json").is_file()
    assert not list(attempt.glob(".scheduler.json.*.tmp"))

    launcher_log = (attempt / "stdout.log").read_text(encoding="utf-8")
    assert "job_id=12345.fake" in launcher_log
    assert "state=F" in launcher_log
    assert "exit_status=0" in launcher_log
    assert "Variable_List" not in launcher_log
    assert "PRIVATE_SETTING" not in launcher_log


def test_pbs_interrupt_requests_qdel_and_records_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        if command[0] == "qsub":
            return subprocess.CompletedProcess(command, 0, "12345.fake\n", "")
        if command[0] == "qstat":
            return subprocess.CompletedProcess(command, 0, "job_state = R\n", "")
        if command[0] == "qdel":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(f"unexpected command: {command}")

    def interrupt_sleep(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("simpleworkflow.pbs.subprocess.run", fake_run)
    monkeypatch.setattr("simpleworkflow.termination.time.sleep", interrupt_sleep)

    attempt = tmp_path / "attempt"
    attempt.mkdir()
    executor = PbsExecutor(
        {
            "qsub": "qsub",
            "qstat": "qstat",
            "qdel": "qdel",
            "poll_interval": 0.01,
            "inherit_environment": True,
            "block": True,
        }
    )

    with pytest.raises(KeyboardInterrupt):
        executor.run(
            "analysis",
            [sys.executable, "-c", "print('ok')"],
            stdout_path=attempt / "stdout.log",
            stderr_path=attempt / "stderr.log",
        )

    scheduler = json.loads((attempt / "scheduler.json").read_text(encoding="utf-8"))
    assert scheduler["job_id"] == "12345.fake"
    assert scheduler["cancel_requested"] is True
    assert scheduler["qdel_argv"] == ["qdel", "12345.fake"]
    assert scheduler["qdel_return_code"] == 0
    assert ["qdel", "12345.fake"] in calls

    launcher_log = (attempt / "stdout.log").read_text(encoding="utf-8")
    assert "qdel: job_id=12345.fake return_code=0" in launcher_log



def _pbs_attempt_executor(tmp_path: Path) -> tuple[PbsExecutor, Path]:
    attempt = tmp_path / "attempt"
    attempt.mkdir()
    return (
        PbsExecutor(
            {
                "qsub": "qsub",
                "qstat": "qstat",
                "qdel": "qdel",
                "poll_interval": 0.001,
                "inherit_environment": True,
                "block": True,
            }
        ),
        attempt,
    )


def test_pbs_retries_transient_qstat_error_then_accepts_terminal_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qstat_calls = 0

    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal qstat_calls
        if command[0] == "qsub":
            return subprocess.CompletedProcess(command, 0, "12345.fake\n", "")
        if command[0] == "qstat":
            qstat_calls += 1
            if qstat_calls == 1:
                return subprocess.CompletedProcess(command, 1, "", "temporary scheduler error\n")
            return subprocess.CompletedProcess(
                command, 0, "job_state = F\nExit_status = 0\n", ""
            )
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr("simpleworkflow.pbs.subprocess.run", fake_run)
    executor, attempt = _pbs_attempt_executor(tmp_path)

    result = executor.run(
        "analysis",
        [sys.executable, "-c", "print('ok')"],
        stdout_path=attempt / "stdout.log",
        stderr_path=attempt / "stderr.log",
    )

    assert result.outcome == "known"
    assert result.return_code == 0
    assert qstat_calls == 2


def test_pbs_persistent_qstat_failure_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qstat_calls = 0

    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal qstat_calls
        if command[0] == "qsub":
            return subprocess.CompletedProcess(command, 0, "12345.fake\n", "")
        if command[0] == "qstat":
            qstat_calls += 1
            return subprocess.CompletedProcess(command, 1, "", "scheduler unavailable\n")
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr("simpleworkflow.pbs.subprocess.run", fake_run)
    executor, attempt = _pbs_attempt_executor(tmp_path)

    result = executor.run(
        "analysis",
        [sys.executable, "-c", "print('ok')"],
        stdout_path=attempt / "stdout.log",
        stderr_path=attempt / "stderr.log",
    )

    assert result.outcome == "unknown"
    assert result.return_code is None
    assert result.reason is not None and "uncertain" in result.reason
    assert qstat_calls == 3


def test_pbs_terminal_state_without_exit_status_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if command[0] == "qsub":
            return subprocess.CompletedProcess(command, 0, "12345.fake\n", "")
        if command[0] == "qstat":
            return subprocess.CompletedProcess(command, 0, "job_state = F\n", "")
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr("simpleworkflow.pbs.subprocess.run", fake_run)
    executor, attempt = _pbs_attempt_executor(tmp_path)

    result = executor.run(
        "analysis",
        [sys.executable, "-c", "print('ok')"],
        stdout_path=attempt / "stdout.log",
        stderr_path=attempt / "stderr.log",
    )

    assert result.outcome == "unknown"
    assert result.return_code is None
    assert result.reason is not None and "without Exit_status" in result.reason


def test_pbs_successful_qsub_without_parseable_job_id_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert command[0] == "qsub"
        return subprocess.CompletedProcess(command, 0, "submitted successfully\n", "")

    monkeypatch.setattr("simpleworkflow.pbs.subprocess.run", fake_run)
    executor, attempt = _pbs_attempt_executor(tmp_path)

    result = executor.run(
        "analysis",
        [sys.executable, "-c", "print('ok')"],
        stdout_path=attempt / "stdout.log",
        stderr_path=attempt / "stderr.log",
    )

    assert result.outcome == "unknown"
    assert result.return_code is None
    assert result.reason is not None and "job ID" in result.reason
    scheduler = json.loads((attempt / "scheduler.json").read_text(encoding="utf-8"))
    assert scheduler["job_id"] is None
    assert scheduler["submission_uncertain"] is True


def test_pbs_qsub_timeout_persists_uncertainty_before_return(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert command[0] == "qsub"
        assert kwargs["timeout"] == 30.0
        raise subprocess.TimeoutExpired(command, 30.0)

    monkeypatch.setattr("simpleworkflow.pbs.subprocess.run", fake_run)
    executor, attempt = _pbs_attempt_executor(tmp_path)

    result = executor.run(
        "analysis",
        [sys.executable, "-c", "print('ok')"],
        stdout_path=attempt / "stdout.log",
        stderr_path=attempt / "stderr.log",
    )

    assert result.outcome == "unknown"
    assert result.return_code is None
    scheduler = json.loads((attempt / "scheduler.json").read_text(encoding="utf-8"))
    assert scheduler["job_id"] is None
    assert scheduler["submission_uncertain"] is True
    assert "timed out" in scheduler["reason"]


def test_pbs_qstat_timeout_becomes_unknown_after_bounded_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qstat_calls = 0

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal qstat_calls
        if command[0] == "qsub":
            assert kwargs["timeout"] == 30.0
            return subprocess.CompletedProcess(command, 0, "12345.fake\n", "")
        if command[0] == "qstat":
            qstat_calls += 1
            assert kwargs["timeout"] == 30.0
            raise subprocess.TimeoutExpired(command, 30.0)
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr("simpleworkflow.pbs.subprocess.run", fake_run)
    executor, attempt = _pbs_attempt_executor(tmp_path)

    result = executor.run(
        "analysis",
        [sys.executable, "-c", "print('ok')"],
        stdout_path=attempt / "stdout.log",
        stderr_path=attempt / "stderr.log",
    )

    assert result.outcome == "unknown"
    assert result.return_code is None
    assert qstat_calls == 3


def test_engine_persists_unknown_pbs_result_and_blocks_resubmission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    def uncertain_run(
        self: PbsExecutor,
        task_name: str,
        argv: object,
        **_kwargs: object,
    ) -> object:
        del self, task_name, argv
        nonlocal calls
        calls += 1
        from simpleworkflow.executor import ExecutionResult

        return ExecutionResult(
            return_code=None,
            metadata={"executor": "pbs", "job_id": "12345.fake"},
            outcome="unknown",
            reason="scheduler result could not be confirmed",
        )

    monkeypatch.setattr(PbsExecutor, "run", uncertain_run)
    config = {
        "workflow": {"name": "unknown-pbs"},
        "tasks": [
            {
                "name": "analysis",
                "executor": "pbs",
                "argv": [sys.executable, "-c", "print('ok')"],
                "pbs": {"queue": "test", "block": True},
            }
        ],
    }
    workdir = tmp_path / ".simpleworkflow"
    engine = WorkflowEngine(config, workdir=workdir)

    assert engine.run() == UNKNOWN_EXIT_CODE
    assert engine.state.get_status("analysis") == "unknown"
    attempt = next((workdir / "runs").glob("*/tasks/*/attempt-001"))
    metadata = json.loads((attempt / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["status"] == "unknown"
    assert metadata["return_code"] is None

    with pytest.raises(RuntimeError, match="não é seguro continuar"):
        engine.run()
    assert calls == 1
    engine.state.close()



def test_pbs_scheduler_identity_update_failure_keeps_submission_uncertain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_calls = 0
    original_write = PbsExecutor._write_scheduler_record

    def flaky_write(path: Path, payload: object) -> None:
        nonlocal write_calls
        write_calls += 1
        if write_calls == 2:
            raise OSError("fsync failed")
        original_write(path, payload)  # type: ignore[arg-type]

    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if command[0] == "qsub":
            return subprocess.CompletedProcess(command, 0, "12345.fake\n", "")
        raise AssertionError(f"qstat must not run after scheduler identity persistence fails: {command}")

    monkeypatch.setattr(PbsExecutor, "_write_scheduler_record", staticmethod(flaky_write))
    monkeypatch.setattr("simpleworkflow.pbs.subprocess.run", fake_run)
    executor, attempt = _pbs_attempt_executor(tmp_path)

    result = executor.run(
        "analysis",
        [sys.executable, "-c", "print('ok')"],
        stdout_path=attempt / "stdout.log",
        stderr_path=attempt / "stderr.log",
    )

    assert result.outcome == "unknown"
    assert result.return_code is None
    assert result.metadata["job_id"] == "12345.fake"
    assert result.reason is not None and "durably updated" in result.reason

    scheduler = json.loads((attempt / "scheduler.json").read_text(encoding="utf-8"))
    assert scheduler["submission_pending"] is True
    assert scheduler["job_id"] is None


def test_pbs_does_not_submit_when_pre_submission_marker_cannot_be_persisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qsub_calls = 0

    def fail_write(_path: Path, _payload: object) -> None:
        raise OSError("disk failure")

    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal qsub_calls
        qsub_calls += 1
        return subprocess.CompletedProcess(command, 0, "12345.fake\n", "")

    monkeypatch.setattr(PbsExecutor, "_write_scheduler_record", staticmethod(fail_write))
    monkeypatch.setattr("simpleworkflow.pbs.subprocess.run", fake_run)
    executor, attempt = _pbs_attempt_executor(tmp_path)

    result = executor.run(
        "analysis",
        [sys.executable, "-c", "print('ok')"],
        stdout_path=attempt / "stdout.log",
        stderr_path=attempt / "stderr.log",
    )

    assert result.outcome == "known"
    assert result.return_code == 127
    assert qsub_calls == 0
    assert result.reason is not None and "before qsub" in result.reason
