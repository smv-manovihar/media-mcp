"""Run the app's processes, and start one again if it dies or stops answering."""
import os
import signal
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from typing import Callable, List, Optional

CHECK_EVERY = 2.0  # Seconds.
ANSWER_WITHIN = 10.0
MISSED_CHECKS = 3  # In a row, before one that was answering counts as hung.
START_WITHIN = 180.0  # The first start downloads and loads things.
RESTARTS = 5  # Without a good stretch in between.
GOOD_STRETCH = 300.0  # Seconds of answering after which the count starts again.
STOP_WITHIN = 5.0
_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # A proxy can't reach this computer.


@dataclass
class Service:
    name: str
    command: List[str]
    health_url: str
    cwd: Optional[str] = None
    again: Optional[List[str]] = None  # The command for a restart, if it differs.


def answers(url: str) -> bool:
    try:
        with _direct.open(url, timeout=ANSWER_WITHIN) as reply:
            return reply.status == 200
    except (OSError, ValueError):
        return False


def stop_tree(process: subprocess.Popen, wait: float = 0) -> None:
    """End a process and all that it started, after giving it a while to end by itself."""
    try:
        process.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        pass
    if os.name == "nt":
        if process.poll() is None:  # Otherwise its number could be another program's by now.
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    else:
        for sign in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, sign)
                process.wait(timeout=STOP_WITHIN)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
    process.wait()


class _Watched:
    def __init__(self, service: Service):
        self.service = service
        self.process: Optional[subprocess.Popen] = None
        self.restarts = 0
        self.gave_up = False
        self.due = 0.0  # When to start it.
        self.started = self.answering_since = 0.0
        self.missed = 0

    def start(self) -> None:
        command = self.service.again if self.restarts and self.service.again else self.service.command
        self.started, self.answering_since, self.missed = time.monotonic(), 0.0, 0
        self.process = subprocess.Popen(command, cwd=self.service.cwd, start_new_session=os.name != "nt")

    def problem(self) -> str:
        """Why it has to be started again, or ""."""
        code = self.process.poll()
        if code is not None:
            return f"stopped (exit code {code})"
        now = time.monotonic()
        if answers(self.service.health_url):
            self.missed = 0
            self.answering_since = self.answering_since or now
            if now - self.answering_since >= GOOD_STRETCH:
                self.restarts = 0
        elif not self.answering_since:
            if now - self.started > START_WITHIN:
                return f"didn't answer within {START_WITHIN:g} seconds of starting"
        else:
            self.missed += 1
            if self.missed >= MISSED_CHECKS:
                return "stopped answering"
        return ""


def supervise(services: List[Service], say: Callable[[str], None] = print) -> int:
    """Until Ctrl+C, or until none can be kept running, which gives 1."""
    watched = [_Watched(service) for service in services]
    try:
        while not all(one.gave_up for one in watched):
            for one in watched:
                if one.gave_up:
                    continue
                if one.process is None:
                    if time.monotonic() < one.due:
                        continue
                    try:
                        one.start()
                        continue
                    except OSError as error:
                        reason = f"couldn't be started ({error})"
                else:
                    reason = one.problem()
                    if not reason:
                        continue
                    stop_tree(one.process)
                    one.process = None
                if one.restarts >= RESTARTS:
                    one.gave_up = True
                    say(f"{one.service.name} {reason}. It failed {RESTARTS + 1} times, so it stays off. "
                        "See the messages above for the cause, then start MediaMCP again.")
                    continue
                delay = 2 ** one.restarts
                one.restarts += 1
                one.due = time.monotonic() + delay
                say(f"{one.service.name} {reason}. Starting it again in {delay} s ({one.restarts}/{RESTARTS}).")
            time.sleep(CHECK_EVERY)
        return 1
    finally:
        # Ctrl+C reaches them too, so they get a moment to save and end.
        for one in watched:
            if one.process is not None:
                stop_tree(one.process, wait=STOP_WITHIN)
