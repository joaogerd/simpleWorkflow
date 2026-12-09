<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/simpleworkflow-logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/simpleworkflow-logo-light.svg">
    <img alt="simpleWorkflow" src="docs/assets/simpleworkflow-logo-light.svg" width="760">
  </picture>
</p>

`simpleWorkflow` is a lightweight YAML workflow runner for scientific pipelines.
It provides dependency ordering, restart-safe state, immutable task attempts and
simple local or PBS execution without requiring a workflow server, a daemon or a
site-specific platform.

It deliberately does **not** compete with Cylc, ecFlow, Airflow or similar
orchestrators. Use it when a researcher needs a small, inspectable and
reproducible workflow that can be installed and understood quickly.

## What it provides

- YAML task definitions with explicit `argv` arguments, never shell command strings;
- dependency-aware, sequential execution;
- `plan`, `validate`, `run`, `status`, `explain`, `reset`, `migrate` and `monitor` commands;
- exclusive execution, persistent state and conservative restart/reuse;
- required input/output validation;
- per-attempt logs and provenance records;
- ISO-8601 cycle expansion for scientific cases;
- controlled local execution and a small PBS foreground-wait backend;
- compact plain terminal output for batch, PBS, CI and redirected logs;
- an optional full-screen terminal monitor for interactive use.

## Deliberate limits

`simpleWorkflow` has no scheduler daemon, web UI, distributed controller,
implicit shell language, remote worker protocol or generalized event system.
Those features belong in larger orchestration platforms.

A `.simpleworkflow` directory belongs to one logical workflow instance. It is
not a registry or manager for many workflows.

## Installation

The project is currently documented for installation from its GitHub source
checkout. Do not assume a package-index release unless one is explicitly
published and documented.

For normal use with the interactive TUI:

```bash
git clone https://github.com/joaogerd/simpleWorkflow.git
cd simpleWorkflow
python -m pip install ".[tui]"
```

For development:

```bash
python -m pip install -e ".[dev]"
```

A Python virtual environment is recommended. The complete beginner installation
guide is available in `docs/tutorial/install.html`.

## Reproducible scientific demonstration

For a fully local, deterministic scientific workflow (synthetic monthly
temperature series, monthly anomalies and trend estimate), see
[the portable scientific example](examples/reproducible-study/README.md).
It uses only Python's standard library, declares required outputs and is
exercised end-to-end in the test suite. It is a software verification case,
not a claim of scientific adoption or measured climate observations.

## Quick start

```bash
swf plan examples/hello.yaml
swf validate examples/hello.yaml
swf run examples/hello.yaml
swf status examples/hello.yaml
swf explain examples/hello.yaml
swf reset examples/hello.yaml
```

Use `--force` to rerun successful tasks and `--dry-run` to inspect rendered
argument vectors without launching processes.

`plan`, `validate`, `status`, `explain` and `run --dry-run` do not create
persistent state when none exists. `status` and `explain` open existing state
read-only. Commands that execute or change state use `.simpleworkflow` beside
the workflow YAML by default, regardless of the shell's current directory.

## Interactive monitor and plain output

With `simpleworkflow[tui]` installed, an ordinary interactive run chooses the
full-screen monitor automatically:

```bash
swf run workflow.yaml
```

The selection mode can be made explicit:

```bash
swf run workflow.yaml --ui plain
swf run workflow.yaml --ui tui
```

`auto` is the default. It uses the TUI only when stdin and stdout are terminals,
`TERM` is usable and the optional dependencies are installed. Redirected output,
pipes, batch/PBS jobs, CI, `TERM=dumb` and installations without `[tui]` continue
to use the compact `TerminalReporter`:

```text
▶ RUN       prepare [local]
✔ OK        prepare [local]
```

A second terminal can attach read-only to the same persisted workflow:

```bash
swf monitor workflow.yaml
```

The monitor reconstructs Monitor, Ciclos, Campanha, Problemas, Logs, the
Inspector and the cycle timeline from `state.sqlite3` plus immutable attempt
files. In 0.6.0 the Inspector is attempt-aware and exposes structured resources
such as launcher stdout/stderr, PBS stdout/stderr, scheduler metadata, PBS job
scripts and recorded input/output files. Selecting a resource opens the same
internal read-only viewer used by the Logs view, with search, copy, reload and
follow/pause support.

Ciclos is a process-by-cycle operational matrix built from the campaign's actual
cycle timestamps, not a fixed 00/06/12/18 schedule. Problemas takes the shortest
available path to failure evidence, preferring PBS stderr, then stderr, PBS
stdout and stdout; when no stream exists it returns to the Inspector with the
persisted reason. Existing files referenced explicitly in visible logs can be
opened conservatively without turning the TUI into a directory browser.

Dates and cycles remain clickable, `/` filters the workflow tree, campaign rows
jump to that day, attempt arrows move through persisted retries, and narrow
terminals switch between workflow and Inspector instead of squeezing both panes.

Closing the monitor with `q` does not cancel execution. If the TUI opened by
`swf run` is closed before the workflow finishes, the workflow continues and the
command waits for its final result. Reopening the monitor reconstructs workflow
state, attempt history and resources from persisted data; it does not depend on
events observed while the TUI was open.

For details, including unrolled scientific campaigns and narrow terminals, see
[Interactive workflow monitor](docs/interactive-monitor.md).

Color remains separately controlled by `--color auto|always|never` and
`NO_COLOR`.

## Workflow format

A task uses `argv`, never a shell command string. Each list item is exactly one
program argument:

```yaml
format_version: 1

workflow:
  name: hello

context:
  python: python

tasks:
  - name: prepare
    argv: ["{python}", "-c", "print('Preparing workflow')"]
```

Task arguments, working directories, environment values and paths can use
context placeholders such as `{python}`, `{case_name}` and
`{cycle_yyyymmddhh}`. See [the workflow format](docs/workflow_format.md).

## One workflow, one state directory

The normal layout is:

```text
WORKFLOW ROOT/
├── workflow.yaml
└── .simpleworkflow/
    ├── state.sqlite3
    ├── lock
    └── runs/
```

For example:

```bash
swf run /work/experiment/workflow.yaml
```

uses:

```text
/work/experiment/.simpleworkflow/state.sqlite3
```

The database stores one workflow instance with its tasks, cycles, current state,
runs, attempts and history. An internal UUID identifies that instance, but users
do not put the UUID in YAML and do not use it to run the workflow.

Move the complete workflow root, including `.simpleworkflow`, to preserve the
same execution naturally. The absolute YAML path is diagnostic metadata, not
workflow identity, and task signatures use portable paths for files inside the
workflow root.

An explicit `--workdir` is supported for deliberate external state placement.
It remains a one-workflow state directory: if the previously bound YAML still
exists, a different existing YAML is rejected from taking over the same state.

See [persistent state model](docs/state-model.md) for the full contract.

## Cycles

Scientific cycles are part of the same logical workflow, not separate
workflows. A cycling campaign therefore keeps one `state.sqlite3` and records
state separately per `(cycle, task)` when it uses the native cycle model.

```text
workflow instance
├── 20180415T000000Z
├── 20180415T060000Z
└── 20180415T120000Z
```

The human `workflow.name` remains unchanged across cycles.

Some scientific workflows deliberately express several cycles as one unrolled
workflow so cross-cycle dependencies are ordinary task dependencies. The
monitor can group those tasks visually from explicit `--cycle` arguments without
creating cycle state or changing execution. Ambiguous and global tasks remain in
a separate `Workflow` section.

## Upgrading state from 0.2.x or 0.3.x

0.4.0 introduced the first explicitly versioned state schema. Legacy databases
are never rewritten automatically.

Inspect first:

```bash
swf migrate workflow.yaml --check
```

Then migrate an unambiguous workflow:

```bash
swf migrate workflow.yaml
```

Migration uses the same local lock as `run` and `reset`, creates a durable backup,
builds the new database separately in a transaction and installs it with an
atomic replacement. If installation fails before replacement completes, the
legacy `state.sqlite3` remains active and the backup is retained.

Legacy shared databases containing multiple logical workflows are detected and
refused unless one instance is explicitly selected and migrated from its own
copy of the legacy state directory.

Read [upgrading to 0.4.0](docs/upgrade-0.4.md) before upgrading an existing
scientific experiment.

## PBS execution

PBS tasks remain intentionally simple. The runner creates one `job.pbs`, submits
it with `qsub`, records the job identifier immediately and consults `qstat` in
the foreground until a final result is available. No service or daemon is used.

```yaml
- name: analysis
  executor: pbs
  argv: [bash, run_analysis.sh, "{cycle_yyyymmddhh}"]
  cwd: "{project_root}"
  pbs:
    queue: pesqmini
    project: monan_das
    walltime: "00:30:00"
    select: 1
    ncpus: 128
    mpiprocs: 128
    omp_threads: 1
    block: true
```

The full contract and JACI-oriented notes are in [PBS execution](docs/pbs.md).

## State, logs and provenance

Runtime files are written below the workflow's `.simpleworkflow/` by default:

```text
.simpleworkflow/
  state.sqlite3
  lock
  runs/<run-id>/
    run.json
    tasks/<task>-<digest>/attempt-001/
      stdout.log          # launcher or local process output
      stderr.log
      metadata.json       # command, inputs, outputs, signature and backend
      job.pbs             # PBS tasks only
      pbs.stdout.log      # PBS job output
      pbs.stderr.log
```

A successful task is reused only when its signature still matches and required
outputs pass their declared checks. Signatures include the effective task,
execution backend, declared environment, safe hashes of relevant inherited
environment values, executable identity and declared input fingerprints. Paths
inside the workflow root are location-independent, so moving the complete case
does not itself force a rerun. Each run also preserves the effective YAML.

The monitor treats SQLite as operational truth. Attempt metadata and logs enrich
the Inspector and Logs views when present; missing or incomplete attempt files
do not make the monitor unusable.

`swf reset` removes current reusable task state but preserves run, attempt,
state-transition and migration history. A later run therefore executes the
cleared tasks again.

See [operations and recovery](docs/operations.md) before using a workflow for a
scientific baseline or PBS campaign.

## Development

```bash
python -m ruff check simpleworkflow
python -m mypy
python -m pytest --cov=simpleworkflow
```

## Legacy implementation

The `legacy/` directory contains historical code from before the package
redesign. It is not distributed, not run by CI and must not be used
by new workflows. See [legacy notes](docs/legacy.md).

## License

This project is licensed under the MIT License.

## Run independently of the terminal

On POSIX systems, start a native controller in its own operating-system session:

```bash
swf run /shared/case/workflow.yaml --detach
```

The command returns after the controller acquires exclusive ownership and publishes
its PID, hostname, log path and initial heartbeat. No `nohup`, terminal multiplexer,
shell background operator or external service is required. The controller inherits
the launching environment and working directory. Activate the scientific environment
before launching; do not update it during a campaign.

Observe the same execution from any terminal with access to the workflow and state:

```bash
swf monitor /shared/case/workflow.yaml
swf status /shared/case/workflow.yaml
```

`monitor` requires the optional `simpleworkflow[tui]` dependencies. Multiple monitors
can read the persisted state; closing a monitor does not stop the controller.
Different user accounts need filesystem read permissions for the workflow, state
and logs. Use the same `--workdir` on every command if a custom state path was used.
Shared storage must support the filesystem locking already required by swf.

The controller writes `.simpleworkflow/controller.log` and atomically updates
`controller.json`, including a heartbeat every two seconds and its final exit code.
Status and the monitor show the host, PID and lifecycle status; a heartbeat older
than 15 seconds is marked `UNRESPONSIVE`, not assumed to be safe to restart.
The controller stays on the original host. This survives terminal/SSH closure,
not host shutdown, administrative process cleanup or workflow failure. It does
not automatically restart or resubmit jobs. Verify existing processes/PBS jobs
before recovering an interrupted execution. A successful launch confirms startup,
not successful completion of the scientific campaign.

Foreground execution remains available without `--detach`. Foreground and detached
CLI runs share a controller lock across initialization and all cycles, in addition
to the existing engine lock. `--detach` rejects `--dry-run` and `--ui tui`; open a
separate monitor instead.

## Contributing, support and publication readiness

Contributions and bug reports are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md)
for the development and review workflow and [SUPPORT.md](SUPPORT.md) for reporting
guidance. An evidence-based [JOSS readiness audit](docs/joss-readiness-audit-2026-11.md)
tracks technical work, open risks, editorial requirements and a conditional submission plan.
This is a working audit, not a claim of journal eligibility.
