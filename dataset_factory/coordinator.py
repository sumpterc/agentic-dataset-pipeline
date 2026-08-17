from __future__ import annotations

import queue
import threading
import time
from pathlib import Path

from .runner import PipelineRunner, RunCancelled, RunPaused
from .store import RunStore, default_home
from .workflow import stores


class RunCoordinator:
    """A single-worker FIFO coordinator for local, disk-bounded execution."""

    def __init__(self, home: Path | None = None):
        self.home = home or default_home()
        self._queue: queue.Queue[str] = queue.Queue()
        self._queued: set[str] = set()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._scanner: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._loop, name="dataset-factory-worker", daemon=True
            )
            self._thread.start()
            self._scanner = threading.Thread(
                target=self._scan_loop, name="dataset-factory-scanner", daemon=True
            )
            self._scanner.start()
        self._recover()

    def _recover(self) -> None:
        for store in stores(self.home):
            if (
                store.get_meta("approved_spec_sha256")
                and store.get_meta("run_state") in {"queued", "running"}
                and store.get_meta("control_state", "running") == "running"
            ):
                self.submit(store.get_meta("run_id"))

    def _scan_loop(self) -> None:
        while True:
            try:
                self._recover()
            except Exception:
                pass
            time.sleep(2)

    def submit(self, run_id: str) -> bool:
        with self._lock:
            if run_id in self._queued:
                return False
            self._queued.add(run_id)
            self._queue.put(run_id)
            return True

    def _loop(self) -> None:
        while True:
            run_id = self._queue.get()
            try:
                store = RunStore.open(run_id, home=self.home)
                control = store.get_meta("control_state", "running")
                if control == "pause_requested":
                    store.acknowledge_control("paused")
                elif control == "cancel_requested":
                    store.acknowledge_control("cancelled")
                elif control == "running":
                    store.set_meta("run_state", "running")
                    PipelineRunner(store).run()
            except (RunPaused, RunCancelled):
                pass
            except Exception as error:
                try:
                    store.set_meta("run_state", "failed")
                    store.append_event(
                        "background_run_failed",
                        {"error": f"{type(error).__name__}: {error}"},
                    )
                except Exception:
                    pass
            finally:
                with self._lock:
                    self._queued.discard(run_id)
                self._queue.task_done()


coordinator = RunCoordinator()
