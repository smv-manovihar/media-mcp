import os
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from helpers import supervisor

# Notes its start in a file and serves the health check. "dies" ends at once, and "hangs"
# stops answering after its first answer.
SERVER = """
import os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
mode, port, starts = sys.argv[1], int(sys.argv[2]), sys.argv[3]
with open(starts, "a") as file:
    file.write(f"{os.getpid()}\\n")
if mode == "dies":
    sys.exit(3)
class Health(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        if mode == "hangs":
            self.wfile.flush()
            self.connection.close()
            time.sleep(600)
HTTPServer(("127.0.0.1", port), Health).serve_forever()
"""


class Enough(Exception):
    pass


class SupervisorTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.said = []
        for name, value in (("CHECK_EVERY", 0.05), ("ANSWER_WITHIN", 0.5), ("RESTARTS", 2), ("STOP_WITHIN", 0.2)):
            patch = mock.patch.object(supervisor, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def service(self, mode):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        starts = self.base / f"{mode}.txt"
        command = [sys.executable, "-c", SERVER, mode, str(port), str(starts)]
        return supervisor.Service(mode, command, f"http://127.0.0.1:{port}/"), starts

    def started(self, starts):
        return len(starts.read_text().split()) if starts.exists() else 0

    def test_one_that_keeps_dying_is_given_up(self):
        service, starts = self.service("dies")
        self.assertEqual(supervisor.supervise([service], self.said.append), 1)
        self.assertEqual(self.started(starts), 3)
        self.assertIn("stays off", self.said[-1])
        self.assertIn("in 2 s", self.said[1])  # Longer each time.

    def test_one_that_hangs_is_replaced_and_all_are_stopped_at_the_end(self):
        hung, hung_starts = self.service("hangs")
        good, good_starts = self.service("serves")
        processes = []
        real_start = supervisor._Watched.start

        def start(watched):
            real_start(watched)
            processes.append(watched.process)

        def say(message):
            self.said.append(message)

        sleep = supervisor.time.sleep
        deadline = supervisor.time.monotonic() + 60

        def stop_when_restarted(seconds):
            if self.started(hung_starts) >= 2 or supervisor.time.monotonic() > deadline:
                raise KeyboardInterrupt
            sleep(seconds)

        with mock.patch.object(supervisor._Watched, "start", start), \
                mock.patch.object(supervisor.time, "sleep", stop_when_restarted), \
                self.assertRaises(KeyboardInterrupt):
            supervisor.supervise([hung, good], say)
        self.assertIn("hangs stopped answering", self.said[0])
        self.assertEqual((self.started(hung_starts), self.started(good_starts)), (2, 1))
        self.assertTrue(all(process.poll() is not None for process in processes))


if __name__ == "__main__":
    unittest.main()
