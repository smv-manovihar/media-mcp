"""The app and a file server that runs on its own use one index."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

WRITER = """
import sys, time
from utils import database
name = sys.argv[1]
if name == "holds":
    with database.chroma_lock:
        print("locked", flush=True)
        time.sleep(600)
if name == "stays":
    def nearest():
        with database.chroma_lock:
            return database.chroma_coll.query(query_embeddings=[[1.0, 3.0, 0.0, 0.0]], n_results=1)["ids"][0]
    with database.chroma_lock:
        database.chroma_coll.upsert(ids=["own"], embeddings=[[0.0, 0.0, 1.0, 0.0]])
    nearest()
    print("ready", flush=True)
    sys.stdin.readline()
    print(*nearest())
    sys.exit()
for i in range(25):
    with database.db.cursor() as cur:
        cur.execute("INSERT INTO files (hash, path, file_type, added_at, updated_at) VALUES (?, ?, 'image', '', '')",
                    (f"{name}{i}", f"{name}/{i}"))
    with database.chroma_lock:
        database.chroma_coll.upsert(ids=[f"{name}{i}"], embeddings=[[1.0, float(i), 0.0, 0.0]])
if name == "counts":
    with database.db.cursor() as cur:
        rows = cur.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    with database.chroma_lock:
        print(rows, database.chroma_coll.count())
"""


class TwoProcessTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        self.env = {**os.environ, "MEDIAMCP_DATABASE_DIR": str(base)}

    def run_writer(self, name):
        process = subprocess.Popen(
            [sys.executable, "-c", WRITER, name], cwd=ROOT, env=self.env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return process

    def finish(self, process):
        output, errors = process.communicate(timeout=180)
        self.assertEqual(process.returncode, 0, errors)
        return output

    def test_both_write_and_nothing_is_lost(self):
        for process in [self.run_writer("a"), self.run_writer("b")]:
            self.finish(process)
        self.assertEqual(self.finish(self.run_writer("counts")).split(), ["75", "75"])

    def test_what_one_writes_the_other_finds_without_a_restart(self):
        stays = self.run_writer("stays")
        self.assertEqual(stays.stdout.readline().strip(), "ready")
        self.finish(self.run_writer("a"))
        stays.stdin.write("\n")
        stays.stdin.flush()
        self.assertEqual(stays.stdout.readline().strip(), "a3")

    def test_a_killed_process_leaves_no_lock(self):
        holder = self.run_writer("holds")
        self.assertEqual(holder.stdout.readline().strip(), "locked")
        holder.kill()
        holder.wait()
        self.finish(self.run_writer("a"))


if __name__ == "__main__":
    unittest.main()
