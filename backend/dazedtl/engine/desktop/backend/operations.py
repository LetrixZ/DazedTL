"""Durable, single-operation workers for the guided desktop tools."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import uuid

from .project import atomic_json, digest
from .manual import system_environment, timestamp
from util import extensions, system

from dazedtl.settings.providers import TEST_ENDPOINTS


@extensions.point
def launch_worker(arguments, **kwargs):
    """Starts an operation's worker process; a host may launch its own worker instead."""
    return system.popen(arguments, **kwargs)


class Operations:
    def __init__(self, workspace, lock):
        self.root = Path(workspace) / "operations"
        self.lock = lock
        self.jobs = {}
        self._active = {}
        for path in self.root.glob("*/job.json"):
            job = json.loads(system.read_text(path))
            if job["status"] == "running":
                job.update(status="interrupted", message="The application closed during this action. Review its log and destination before running it again.")
                atomic_json(path, job)
            self.jobs[job["id"]] = job

    @property
    def active(self):
        return self.active_id() or ""

    def active_id(self, project_id=None):
        ids = {project_id} if isinstance(project_id, str) else set(project_id or ())
        with self.lock:
            for identity, entry in self._active.items():
                if not entry["worker"].is_alive():
                    continue
                if project_id is None or entry["project_id"] in ids:
                    return identity
        return None

    def running(self, project_id=None):
        return self.active_id(project_id) is not None

    def save(self, job):
        job["updated"] = timestamp()
        atomic_json(self.root / job["id"] / "job.json", job)

    def start(self, plan):
        with self.lock:
            if self.running(plan["project_id"]):
                raise ValueError("Wait for this project's current tool action to finish.")
            identity = uuid.uuid4().hex
            directory = self.root / identity
            directory.mkdir(parents=True)
            atomic_json(directory / "plan.json", plan)
            job = {"id": identity, "created": timestamp(), "project_id": plan["project_id"], "action": plan["action"],
                   "label": plan["label"], "status": "running", "message": "Starting…", "log": [], "result": None,
                   "plan_hash": digest(system.read_bytes(directory / "plan.json"))}
            self.jobs[identity] = job
            self.save(job)
            worker = threading.Thread(target=self._run, args=(identity,), daemon=False)
            self._active[identity] = {
                "project_id": plan["project_id"],
                "worker": worker,
                "process": None,
                "stopping": threading.Event(),
            }
            worker.start()
            return json.loads(json.dumps(job))

    def _run(self, identity):
        job = self.jobs[identity]
        entry = self._active[identity]
        directory = self.root / identity
        try:
            plan = directory / "plan.json"
            if plan.is_symlink() or digest(system.read_bytes(plan)) != job["plan_hash"]:
                raise ValueError("The saved action changed. Preview it again.")
            environment = system_environment(
                "ProgramFiles", "ProgramFiles(x86)", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_ATTR_NOSYSTEM",
                # Text QA and the release playtest run the game in the app's
                # Electron.
                "DAZEDTL_ELECTRON",
                # A test scenario's stand-ins for the presets
                # (settings/providers.TEST_ENDPOINTS).
                *TEST_ENDPOINTS,
            )
            environment.update(DAZEDTL_DESKTOP_WORKSPACE=str(self.root.parent), PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1", PYTHON_DOTENV_DISABLED="1")
            if os.getenv('DAZEDTL_TEST_OFFLINE') == '1':
                environment['DAZEDTL_TEST_OFFLINE'] = '1'
            with (directory / "worker.log").open("a", encoding="utf-8") as errors:
                process = launch_worker([sys.executable, "-u", str(Path(__file__).with_name("workflow_worker.py")), str(plan)],
                                        cwd=directory, env=environment, stdout=subprocess.PIPE, stdin=subprocess.PIPE, stderr=errors,
                                        encoding="utf-8", text=True, bufsize=1, group=True)
                with self.lock:
                    entry["process"] = process
                    if entry["stopping"].is_set():
                        self._request_stop(process)
                for line in process.stdout:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    with self.lock:
                        if event.get("event") == "log":
                            job["log"] = (job["log"] + [str(event["message"])[:4000]])[-80:]
                            job["message"] = str(event["message"])[:1000]
                            job["activity"] = event.get("activity")
                        elif event.get("event") == "finished":
                            job.update(status=event["status"], message=event["message"], result=event.get("result"))
                        self.save(job)
                process.wait()
            with self.lock:
                if job["status"] == "running":
                    job.update(status="interrupted", message="The worker exited before completion. Review the destination before retrying.")
                self.save(job)
        except Exception as exc:
            with self.lock:
                job.update(status="failed", message=str(exc) if isinstance(exc, ValueError) else f"{type(exc).__name__}: tool action failed.")
                self.save(job)
        finally:
            with self.lock:
                self._active.pop(identity, None)

    def _request_stop(self, process):
        if process and process.poll() is None:
            try:
                process.stdin.write("stop\n")
                process.stdin.flush()
            except (BrokenPipeError, OSError):
                pass

    def stop(self, identity):
        with self.lock:
            entry = self._active.get(identity)
            if not entry or not entry["worker"].is_alive():
                raise ValueError("This tool action is no longer running.")
            entry["stopping"].set()
            self._request_stop(entry["process"])
            self.jobs[identity]["message"] = "Stopping at the next safe boundary."
            self.jobs[identity]["stopping"] = True
            self.save(self.jobs[identity])
            return self.jobs[identity]

    def close(self):
        with self.lock:
            entries = list(self._active.items())
        for identity, _entry in entries:
            try:
                self.stop(identity)
            except ValueError:
                pass
        for _identity, entry in entries:
            entry["worker"].join(timeout=5)
        with self.lock:
            processes = [entry["process"] for entry in self._active.values() if entry["process"]]
        for process in processes:
            if process.poll() is None:
                system.stop_tree(process)
        for _identity, entry in entries:
            entry["worker"].join(timeout=3)
