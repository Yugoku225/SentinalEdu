"""Background assessment worker (Phase 10 R8, DECISIONS D-30 decision 4).

One daemon thread per storage directory runs the unchanged workflow (`run_assessment`) for each new
upload, one at a time, so students never wait on Gemini and API calls are never made in parallel
(free-tier quota). No Celery or Redis (D-23): a queue.Queue inside the Streamlit process is enough
for a single-school demo.

- An attempt that was replaced by a newer upload before it ran is skipped (no wasted Gemini calls).
- On start, uploads still waiting (status UPLOADED, current, from a student) are queued again, so a
  restart of the app loses nothing.
- Only freshly uploaded submissions are assessed; queueing one twice never runs it twice.
- A failing submission never stops the worker; the failure is already in the audit log, which
  teachers see under "Submissions & Agents".
"""
import logging
import queue
import threading
from typing import Callable

from sentineledu.schemas.submission import SubmissionStatus as S
from sentineledu.workflow.assessment_workflow import run_assessment
from sentineledu.workflow.steps import WorkflowDeps

log = logging.getLogger("sentineledu.worker")

_workers: dict[str, "AssessmentWorker"] = {}
_lock = threading.Lock()


class AssessmentWorker:
    def __init__(self, deps: WorkflowDeps, *, recover: bool = True):
        self.deps = deps
        self.queue: queue.Queue[str] = queue.Queue()
        self._queued: set[str] = set()
        self._qlock = threading.Lock()
        self.processed: list[tuple[str, str]] = []  # (submission_id, outcome), for monitoring and tests
        self.thread = threading.Thread(target=self._loop, name="sentineledu-assessment-worker", daemon=True)
        self.thread.start()
        if recover:
            self.recover()

    def enqueue(self, submission_id: str) -> None:
        with self._qlock:
            if submission_id in self._queued:
                return
            self._queued.add(submission_id)
        self.queue.put(submission_id)

    def recover(self) -> int:
        waiting = [s for s in self.deps.storage.list_submissions()
                   if s.status == S.UPLOADED and s.is_current and s.student_user_id]
        for s in waiting:
            self.enqueue(s.submission_id)
        return len(waiting)

    @property
    def pending(self) -> int:
        return self.queue.unfinished_tasks

    def wait_idle(self, timeout: float = 60.0) -> bool:
        """For tests and the CLI: wait until everything queued so far has been processed."""
        import time
        end = time.monotonic() + timeout
        while self.queue.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.05)
        return self.queue.unfinished_tasks == 0

    def _loop(self) -> None:
        while True:
            sid = self.queue.get()
            try:
                sub = self.deps.storage.get_submission(sid)
                if not sub.is_current:
                    self.deps.storage.log_step(sid, "worker", "skipped", detail="replaced by a newer upload before assessment")
                    self.processed.append((sid, "skipped"))
                    continue
                if sub.status != S.UPLOADED:  # already assessed: re-runs are a teacher's decision, never automatic
                    self.processed.append((sid, "already assessed"))
                    continue
                run = run_assessment(sid, self.deps)
                self.processed.append((sid, run.status.value))
            except Exception as e:  # noqa: BLE001 - the worker must survive any single failure
                log.exception("assessment of %s failed", sid)
                try:
                    self.deps.storage.log_step(sid, "worker", "error", error=f"{type(e).__name__}: {e}")
                except Exception:  # noqa: BLE001
                    pass
                self.processed.append((sid, "error"))
            finally:
                with self._qlock:
                    self._queued.discard(sid)
                self.queue.task_done()


def get_worker(deps: WorkflowDeps) -> AssessmentWorker:
    """The worker for this storage directory (one per process)."""
    key = str(deps.storage.root.resolve())
    with _lock:
        if key not in _workers:
            _workers[key] = AssessmentWorker(deps)
        return _workers[key]


def submit_callback(deps: WorkflowDeps) -> Callable[[str], None]:
    return get_worker(deps).enqueue
