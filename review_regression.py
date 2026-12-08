"""Regression checks for locked submissions, lifecycle and bounded creation."""
import concurrent.futures
from pathlib import Path
import sqlite3
import tempfile
import time
import server


def run():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "legacy.sqlite"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE classes(token TEXT PRIMARY KEY,title TEXT NOT NULL,duration INTEGER NOT NULL,started REAL)")
            db.execute("INSERT INTO classes VALUES ('legacy','old',900,NULL)")
        store = server.Store(path)
        with store.connection() as db:
            assert abs(db.execute("SELECT created FROM classes WHERE token='legacy'").fetchone()[0] - time.time()) < 5
        def request(method, route, token="", body=None):
            return store.dispatch(method, route, token, body or {})
        def create():
            return request("POST", "/api/classes", body={"title": "test", "duration": 900})["teacherToken"]
        teacher = create()
        group = request("GET", "/api/teacher", teacher)["groups"][0]
        roles = [r["token"] for r in group["roles"]]
        answer = group["solution"]
        wrong = {**answer, "time": next(v for v in group["fields"][0]["options"] if v != answer["time"])}
        def start_ready():
            request("POST", "/api/teacher/start", teacher)
            for role in roles:
                request("POST", "/api/student/ready", role, {"ready": True})
        start_ready()
        saved = request("POST", "/api/student/submit", roles[0], {"answers": answer})["submission"]
        assert request("POST", "/api/student/submit", roles[1], {"answers": wrong})["submission"] == saved
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda i: request("POST", "/api/student/submit", roles[i % 5], {"answers": wrong if i % 2 else answer}), range(20)))
        assert all(r["submission"] == saved for r in results)
        request("POST", "/api/teacher/reset", teacher)
        start_ready()
        assert request("POST", "/api/student/submit", roles[0], {"answers": wrong})["submission"]["correct"] is False
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda i: request("POST", "/api/student/submit", roles[i % 5], {"answers": answer if i == 5 else wrong}), range(20)))
        assert request("GET", "/api/student", roles[0])["submission"]["correct"] is True
        with store.connection() as db:
            db.execute("UPDATE classes SET created=?", (time.time() - 8 * 86400,))
        try:
            request("GET", "/api/student", roles[0])
            raise AssertionError("expired student authorized")
        except server.APIError as exc:
            assert exc.status == 401
        with store.connection() as db:
            assert all(db.execute("SELECT COUNT(*) FROM " + name).fetchone()[0] == 0 for name in ("classes", "groups", "roles"))
        # Fill capacity with expired rows; a new class must reclaim the slots.
        with store.connection() as db:
            db.executemany("INSERT INTO classes VALUES (?,?,?,NULL,?)", [("expired-" + str(i), "old", 900, time.time() - 8 * 86400) for i in range(server.MAX_CLASSES)])
        fresh = create()
        for _ in range(server.CREATE_PER_MINUTE - 1):
            create()
        try:
            create()
            raise AssertionError("creation throttle missing")
        except server.APIError as exc:
            assert exc.status == 429 and "每分钟" in exc.message
        with store.connection() as db:
            db.execute("UPDATE classes SET created=?", (time.time() - 61,))
        create()
        with store.connection() as db:
            db.execute("UPDATE classes SET created=? WHERE token=?", (time.time() - 8 * 86400, fresh))
        try:
            request("GET", "/api/teacher", fresh)
            raise AssertionError("expired teacher authorized")
        except server.APIError as exc:
            assert exc.status == 401
    print("PASS: migration; correct-result lock; concurrent submit races; reset unlock; TTL child cleanup; capacity recovery; persisted global creation throttle.")


if __name__ == "__main__":
    run()
