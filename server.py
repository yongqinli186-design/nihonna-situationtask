"""Standard-library classroom server. Run: python server.py [--self-test]."""
from __future__ import annotations

import argparse
import contextlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import copy
import sqlite3
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parent
MAX_BODY = 16 * 1024
MAX_CLASSES = 200
EXPIRY_DAYS = 7
CREATE_PER_MINUTE = 20
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}


def load_scenarios(path=ROOT / "scenarios.json"):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    assert isinstance(data["focus"], str) and data["duration"] == 900
    assert len(data["scenarios"]) == 6
    assert len({s["id"] for s in data["scenarios"]}) == 6
    for s in data["scenarios"]:
        assert len(s["fields"]) == len(s["roles"]) == 5
        keys = {f["key"] for f in s["fields"]}
        assert len(keys) == 5 and set(s["solution"]) == keys
        assert {r["field"] for r in s["roles"]} == keys
        assert len({r["name"] for r in s["roles"]}) == 5
        for f in s["fields"]:
            assert len(f["options"]) == len(set(f["options"])) == 3
            assert all(isinstance(v, str) and v for v in f["options"])
            assert s["solution"][f["key"]] in f["options"]
        for r in s["roles"]:
            assert all(isinstance(r[k], str) and r[k] for k in ("name", "clueJp", "clueZh", "contribution"))
            assert isinstance(r["need"], list) and len(r["need"]) == 4
            assert s["solution"][r["field"]] in r["clueJp"]
            # No other field's answer, including role titles, may appear on a card.
            text = json.dumps(r, ensure_ascii=False)
            for key, value in s["solution"].items():
                if key != r["field"]:
                    assert value not in text, (s["id"], r["name"], key)
    return data


OPTION_ZH = {
    "student-card": [["十点", "十二点", "十四点"], ["保健室", "学生事务处", "音乐室"], ["森葵", "星野由衣", "川村莲"], ["蓝色卡套的学生证", "红色卡套的学生证", "白色卡套的学生证"], ["确认", "领取", "送交"]],
    "projector": [["九点", "十一点", "十五点"], ["广播室", "事务室", "理科教室"], ["水野空", "花田陆", "月冈奈奈"], ["P1号投影仪", "P2号投影仪", "P3号投影仪"], ["归还", "借用", "检查"]],
    "club-poster": [["十三点", "十六点", "十八点"], ["美术室", "体育馆", "教室"], ["青叶美绪", "樱井永久", "海野圭"], ["电影海报", "摄影海报", "音乐海报"], ["制作", "张贴", "收拾"]],
    "schoolbag": [["八点", "十点半", "十二点半"], ["食堂", "图书室", "会议室"], ["风间春", "小森歌", "野原莉央"], ["绿色书包", "黑色书包", "黄色书包"], ["找到了", "搬运了", "寄存了"]],
    "welcome-materials": [["九点半", "十一点半", "十四点半"], ["接待处", "礼堂", "中庭"], ["白石绘麻", "若林苍", "夏目凛"], ["导览图", "姓名牌", "宣传册"], ["清点", "分发", "摆放"]],
    "library-booking": [["十点十五分", "十三点十五分", "十七点十五分"], ["一楼服务台", "二楼服务台", "三楼服务台"], ["雨宫汐", "朝仓芽衣", "木下翼"], ["A学习室", "B学习室", "C学习室"], ["预约", "变更", "取消"]]
}


def classroom_scene(template):
    scene = copy.deepcopy(template)
    for i, field in enumerate(scene["fields"]):
        key = field["key"]
        old = scene["solution"][key]
        index = secrets.randbelow(3)
        answer = field["options"][index]
        scene["solution"][key] = answer
        role = next(r for r in scene["roles"] if r["field"] == key)
        role["clueJp"] = role["clueJp"].replace(old, answer)
        role["clueZh"] = field["label"] + "：" + OPTION_ZH[scene["id"]][i][index] + "。这里只知道这一项；人物与物品均为虚构。"
        role["contribution"] = "先向其他四位同伴提问并交流自己的独有信息，确认已完成讨论后再点准备；你只知道" + field["label"] + "。"
    return scene


class APIError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


class Store:
    def __init__(self, path, catalog=None):
        self.path = Path(path)
        self.catalog = catalog or load_scenarios()
        self.scenes = {s["id"]: s for s in self.catalog["scenarios"]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS classes (
                    token TEXT PRIMARY KEY, title TEXT NOT NULL,
                    duration INTEGER NOT NULL, started REAL);
                CREATE TABLE IF NOT EXISTS groups (
                    class_token TEXT NOT NULL REFERENCES classes(token),
                    scene TEXT NOT NULL, submission TEXT, snapshot TEXT NOT NULL,
                    PRIMARY KEY(class_token, scene));
                CREATE TABLE IF NOT EXISTS roles (
                    token TEXT PRIMARY KEY,
                    class_token TEXT NOT NULL REFERENCES classes(token),
                    scene TEXT NOT NULL, role_index INTEGER NOT NULL,
                    ready INTEGER NOT NULL DEFAULT 0,
                    opened INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(class_token, scene, role_index));
            """)
            if "created" not in {row[1] for row in db.execute("PRAGMA table_info(classes)")}:
                db.execute("ALTER TABLE classes ADD COLUMN created REAL")
            db.execute("UPDATE classes SET created=? WHERE created IS NULL", (time.time(),))

    def cleanup(self):
        # Commit cleanup independently so a subsequent invalid-token error cannot undo it.
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            cutoff = time.time() - EXPIRY_DAYS * 86400
            db.execute("DELETE FROM roles WHERE class_token IN (SELECT token FROM classes WHERE created<=?)", (cutoff,))
            db.execute("DELETE FROM groups WHERE class_token IN (SELECT token FROM classes WHERE created<=?)", (cutoff,))
            db.execute("DELETE FROM classes WHERE created<=?", (cutoff,))

    @contextlib.contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def teacher(self, db, token):
        row = db.execute("SELECT * FROM classes WHERE token=?", (token,)).fetchone()
        if row is None:
            raise APIError(401, "无效的教师凭证")
        return row

    def student(self, db, token):
        row = db.execute("SELECT * FROM roles WHERE token=?", (token,)).fetchone()
        if row is None:
            raise APIError(401, "无效的角色凭证")
        return row

    def teacher_state(self, db, token):
        c = self.teacher(db, token)
        groups = []
        for template in self.scenes.values():
            s = json.loads(db.execute("SELECT snapshot FROM groups WHERE class_token=? AND scene=?", (token, template["id"])).fetchone()[0])
            roles = db.execute("SELECT * FROM roles WHERE class_token=? AND scene=? ORDER BY role_index", (token, s["id"])).fetchall()
            sub = db.execute("SELECT submission FROM groups WHERE class_token=? AND scene=?", (token, s["id"])).fetchone()[0]
            groups.append({**{k: s[k] for k in ("id", "title", "subtitle", "brief", "fields", "solution")},
                           "roles": [{"name": s["roles"][r["role_index"]]["name"], "token": r["token"], "ready": bool(r["ready"]), "opened": bool(r["opened"])} for r in roles],
                           "submission": json.loads(sub) if sub else None})
        return {"title": c["title"], "duration": c["duration"], "startedAt": c["started"], "groups": groups}

    def student_state(self, db, token):
        r = self.student(db, token)
        c = self.teacher(db, r["class_token"])
        s = json.loads(db.execute("SELECT snapshot FROM groups WHERE class_token=? AND scene=?", (r["class_token"], r["scene"])).fetchone()[0])
        role = s["roles"][r["role_index"]]
        sub = db.execute("SELECT submission FROM groups WHERE class_token=? AND scene=?", (r["class_token"], r["scene"])).fetchone()[0]
        count = db.execute("SELECT SUM(ready) FROM roles WHERE class_token=? AND scene=?", (r["class_token"], r["scene"])).fetchone()[0]
        return {"classTitle": c["title"], "groupId": s["id"], "title": s["title"], "brief": s["brief"],
                "focus": self.catalog["focus"], "duration": c["duration"], "startedAt": c["started"],
                "role": {**{k: role[k] for k in ("name", "clueJp", "clueZh", "need", "contribution")}, "index": r["role_index"]},
                "fields": s["fields"], "ready": bool(r["ready"]), "readyCount": count,
                "submission": json.loads(sub) if sub else None, "phrases": self.catalog["phrases"]}

    def dispatch(self, method, path, token, body):
        if method == "GET" and path == "/api/health":
            return {"ok": True, "expiryDays": EXPIRY_DAYS}
        if method == "GET" and path == "/api/catalog":
            return {"scenarios": [{**{k: s[k] for k in ("id", "title", "subtitle", "icon", "brief")}, "roles": [r["name"] for r in s["roles"]]} for s in self.scenes.values()],
                    **{k: self.catalog[k] for k in ("focus", "phrases", "duration")}, "expiryDays": EXPIRY_DAYS}
        routes = {("POST", "/api/classes"), ("GET", "/api/teacher"), ("POST", "/api/teacher/start"),
                  ("POST", "/api/teacher/reset"), ("GET", "/api/student"),
                  ("POST", "/api/student/ready"), ("POST", "/api/student/submit")}
        if (method, path) not in routes:
            raise APIError(404, "接口不存在")
        self.cleanup()
        with self.connection() as db:
            # Serialize readiness, submission, reset and creation-cap checks atomically.
            db.execute("BEGIN IMMEDIATE")
            if path == "/api/classes":
                if set(body) != {"title", "duration"}:
                    raise APIError(400, "需要 title 和 duration")
                title, duration = body["title"], body["duration"]
                if not isinstance(title, str) or not 1 <= len(title.strip()) <= 100:
                    raise APIError(400, "班级标题须为1至100个字符")
                if type(duration) is not int or not 300 <= duration <= 3600:
                    raise APIError(400, "时长须为300至3600的整数秒")
                if db.execute("SELECT COUNT(*) FROM classes").fetchone()[0] >= MAX_CLASSES:
                    raise APIError(429, "班级数量已达上限，请联系本机管理员")
                now = time.time()
                if db.execute("SELECT COUNT(*) FROM classes WHERE created>?", (now - 60,)).fetchone()[0] >= CREATE_PER_MINUTE:
                    raise APIError(429, "全站每分钟最多创建20个课堂，请稍后重试")
                teacher_token = secrets.token_urlsafe(32)
                db.execute("INSERT INTO classes(token,title,duration,started,created) VALUES (?,?,?,NULL,?)", (teacher_token, title.strip(), duration, now))
                for s in self.scenes.values():
                    snapshot = json.dumps(classroom_scene(s), ensure_ascii=False)
                    db.execute("INSERT INTO groups VALUES (?,?,NULL,?)", (teacher_token, s["id"], snapshot))
                    for i in range(5):
                        db.execute("INSERT INTO roles(token,class_token,scene,role_index) VALUES (?,?,?,?)", (secrets.token_urlsafe(32), teacher_token, s["id"], i))
                return {"teacherToken": teacher_token}
            if path.startswith("/api/teacher"):
                self.teacher(db, token)
                if method == "POST" and body:
                    raise APIError(400, "该接口不接受额外字段")
                if path.endswith("/start"):
                    db.execute("UPDATE classes SET started=COALESCE(started,?) WHERE token=?", (time.time(), token))
                elif path.endswith("/reset"):
                    db.execute("UPDATE classes SET started=NULL WHERE token=?", (token,))
                    db.execute("UPDATE roles SET ready=0 WHERE class_token=?", (token,))
                    db.execute("UPDATE groups SET submission=NULL WHERE class_token=?", (token,))
                return self.teacher_state(db, token)
            r = self.student(db, token)
            if method == "GET":
                db.execute("UPDATE roles SET opened=1 WHERE token=?", (token,))
            elif path.endswith("/ready"):
                if set(body) != {"ready"} or type(body["ready"]) is not bool:
                    raise APIError(400, "ready 必须为布尔值")
                db.execute("UPDATE roles SET ready=? WHERE token=?", (int(body["ready"]), token))
            elif path.endswith("/submit"):
                prior = db.execute("SELECT submission FROM groups WHERE class_token=? AND scene=?", (r["class_token"], r["scene"])).fetchone()[0]
                if prior and json.loads(prior)["correct"]:
                    return self.student_state(db, token)
                c = self.teacher(db, r["class_token"])
                if c["started"] is None:
                    raise APIError(409, "请等待教师开始")
                count = db.execute("SELECT SUM(ready) FROM roles WHERE class_token=? AND scene=?", (r["class_token"], r["scene"])).fetchone()[0]
                if count != 5:
                    raise APIError(409, "需要五位成员全部确认已讨论")
                s = json.loads(db.execute("SELECT snapshot FROM groups WHERE class_token=? AND scene=?", (r["class_token"], r["scene"])).fetchone()[0])
                answers = body.get("answers")
                if set(body) != {"answers"} or not isinstance(answers, dict) or set(answers) != set(s["solution"]):
                    raise APIError(400, "请提交完整的五个字段")
                if any(not isinstance(answers[f["key"]], str) or answers[f["key"]] not in f["options"] for f in s["fields"]):
                    raise APIError(400, "答案必须来自给定选项")
                sub = {"answers": answers, "correct": answers == s["solution"], "submittedAt": time.time()}
                db.execute("UPDATE groups SET submission=? WHERE class_token=? AND scene=?", (json.dumps(sub, ensure_ascii=False), r["class_token"], r["scene"]))
            return self.student_state(db, token)


class Handler(BaseHTTPRequestHandler):
    server_version = "CampusTask/1"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *_args):
        # URLs and Authorization headers can contain capability tokens.
        pass

    def send_error(self, code, message=None, explain=None):
        self.reply(code, {"error": "请求无效"})

    def reply(self, status, value, content_type="application/json; charset=utf-8"):
        data = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(data)

    def body(self):
        if self.headers.get("Transfer-Encoding"):
            raise APIError(400, "不支持分块请求")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) > 1:
            raise APIError(400, "重复的 Content-Length")
        try:
            size = int(lengths[0]) if lengths else 0
        except ValueError:
            raise APIError(400, "Content-Length 无效") from None
        if size < 0:
            raise APIError(400, "Content-Length 无效")
        if size > MAX_BODY:
            raise APIError(413, "请求正文超过16KB")
        if size == 0:
            return {}
        if self.headers.get_content_type() != "application/json":
            raise APIError(415, "请使用 application/json")
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise APIError(400, "请求正文不完整")
        def unique_object(pairs):
            obj = {}
            for key, value in pairs:
                if key in obj:
                    raise ValueError("duplicate key")
                obj[key] = value
            return obj
        try:
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                               parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite")))
        except (ValueError, UnicodeError, RecursionError):
            raise APIError(400, "JSON 正文无效") from None
        if not isinstance(value, dict):
            raise APIError(400, "JSON 正文必须为对象")
        return value

    def handle_request(self):
        try:
            if self.command == "GET" and self.path in STATIC:
                filename, kind = STATIC[self.path]
                target = ROOT / "web" / filename
                if not target.is_file() or target.is_symlink():
                    raise APIError(404, "页面文件不存在")
                self.reply(200, target.read_bytes(), kind)
                return
            if not self.path.startswith("/api/"):
                raise APIError(404, "路径不存在")
            body = self.body() if self.command == "POST" else {}
            auth = self.headers.get("Authorization", "")
            token = auth[7:] if auth.startswith("Bearer ") and len(auth) <= 256 else ""
            result = self.server.store.dispatch(self.command, self.path, token, body)
            self.reply(200, result)
        except APIError as exc:
            self.reply(exc.status, {"error": exc.message})
        except sqlite3.Error:
            self.reply(503, {"error": "存储暂时不可用"})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:
            self.reply(500, {"error": "服务器内部错误"})

    do_GET = handle_request
    do_POST = handle_request


class Server(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, address, store):
        self.store = store
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        # Do not emit raw request data or capability tokens through tracebacks.
        pass


def self_test():
    catalog = load_scenarios()
    from unittest.mock import patch
    for scene in catalog["scenarios"]:
        with patch.object(secrets, "randbelow", return_value=0):
            first = classroom_scene(scene)
        with patch.object(secrets, "randbelow", return_value=2):
            second = classroom_scene(scene)
        assert all(first["solution"][k] != second["solution"][k] for k in first["solution"])
        for snapshot in (first, second):
            for role in snapshot["roles"]:
                text = json.dumps(role, ensure_ascii=False)
                assert snapshot["solution"][role["field"]] in role["clueJp"]
                assert all(v not in text for k, v in snapshot["solution"].items() if k != role["field"])
    with tempfile.TemporaryDirectory(prefix="campus-test-") as folder:
        path = Path(folder) / "classes.sqlite"
        store = Store(path, catalog)
        with Server(("127.0.0.1", 0), store) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            calls = 0
            def call(method, route, body=None, token="", expected=200, raw=None):
                nonlocal calls
                calls += 1
                con = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                payload = raw if raw is not None else json.dumps(body).encode() if body is not None else None
                headers = {"Content-Type": "application/json"}
                if token:
                    headers["Authorization"] = "Bearer " + token
                try:
                    con.request(method, route, body=payload, headers=headers)
                    res = con.getresponse()
                    content = res.read()
                    assert res.status == expected, (route, res.status, content)
                    assert res.getheader("Cache-Control") == "no-store"
                    assert res.getheader("Access-Control-Allow-Origin") is None
                    assert res.getheader("Referrer-Policy") == "no-referrer"
                    return json.loads(content)
                finally:
                    con.close()
            try:
                assert call("GET", "/api/health") == {"ok": True, "expiryDays": EXPIRY_DAYS}
                cat = call("GET", "/api/catalog")
                assert len(cat["scenarios"]) == 6 and "solution" not in json.dumps(cat)
                call("POST", "/api/classes", {"title": "x", "duration": True}, expected=400)
                call("POST", "/api/classes", raw=b"{bad", expected=400)
                call("POST", "/api/classes", raw=b" " * (MAX_BODY + 1), expected=413)
                teacher = call("POST", "/api/classes", {"title": "测试课堂", "duration": 900})["teacherToken"]
                state = call("GET", "/api/teacher", token=teacher)
                assert state["startedAt"] is None and len(state["groups"]) == 6
                tokens = [r["token"] for g in state["groups"] for r in g["roles"]]
                assert len(set(tokens + [teacher])) == 31 and all(len(t) >= 43 for t in tokens)
                call("GET", "/api/teacher", token=tokens[0], expected=401)
                call("GET", "/api/student", token=teacher, expected=401)
                group = state["groups"][0]
                answer = group["solution"]
                call("POST", "/api/student/submit", {"answers": answer}, tokens[0], expected=409)
                for i, token in enumerate(tokens):
                    student = call("GET", "/api/student", token=token)
                    assert student["role"]["index"] == i % 5
                    assert not ({"solution", "roles", "token", "teacherToken"} & student.keys())
                    encoded = json.dumps(student)
                    assert teacher not in encoded and not any(t in encoded for t in tokens)
                started = call("POST", "/api/teacher/start", {}, teacher)["startedAt"]
                assert call("POST", "/api/teacher/start", {}, teacher)["startedAt"] == started
                call("POST", "/api/student/submit", {"answers": answer}, tokens[0], expected=409)
                for token in tokens[:5]:
                    call("POST", "/api/student/ready", {"ready": True}, token)
                call("POST", "/api/student/ready", {"ready": 1}, tokens[0], expected=400)
                call("POST", "/api/student/submit", {"answers": {}}, tokens[0], expected=400)
                call("POST", "/api/student/submit", {"answers": {**answer, "extra": "x"}}, tokens[0], expected=400)
                call("POST", "/api/student/submit", {"answers": {**answer, "time": "bad"}}, tokens[0], expected=400)
                wrong = {**answer, "time": next(x for x in group["fields"][0]["options"] if x != answer["time"])}
                assert call("POST", "/api/student/submit", {"answers": wrong}, tokens[4])["submission"]["correct"] is False
                result = call("POST", "/api/student/submit", {"answers": answer}, tokens[2])
                assert result["submission"]["correct"] is True
                assert set(result["submission"]) == {"answers", "correct", "submittedAt"}
                assert call("GET", "/api/student", token=tokens[1])["submission"] == result["submission"]
                for other_group in state["groups"][1:]:
                    for other_role in other_group["roles"]:
                        call("POST", "/api/student/ready", {"ready": True}, other_role["token"])
                    completed = call("POST", "/api/student/submit", {"answers": other_group["solution"]}, other_group["roles"][4]["token"])
                    assert completed["submission"]["correct"] is True
                persisted = Store(path).dispatch("GET", "/api/teacher", teacher, {})
                assert persisted["groups"][0]["submission"]["correct"] is True
                reset = call("POST", "/api/teacher/reset", {}, teacher)
                assert reset["startedAt"] is None
                assert [r["token"] for g in reset["groups"] for r in g["roles"]] == tokens
                assert all(g["submission"] is None and all(not r["ready"] for r in g["roles"]) for g in reset["groups"])
                for route in ("/server.py", "/scenarios.json", "/data/classes.sqlite", "/../server.py", "/web/index.html", "/api/nope"):
                    call("GET", route, expected=404)
                with store.connection() as db:
                    for i in range(MAX_CLASSES - 1):
                        db.execute("INSERT INTO classes(token,title,duration,started,created) VALUES (?,?,?,NULL,?)", ("test-cap-" + str(i), "cap", 900, time.time() - 120))
                call("POST", "/api/classes", {"title": "overflow", "duration": 900}, expected=429)
                print(f"PASS: 6 scenes, 30 private cards, {calls} HTTP checks; persistence, auth, grading, reset, size/cap limits and whitelist. Temporary server closed.")
            finally:
                server.shutdown()
                thread.join(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="Run isolated checks and exit")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8768"))
    if not 1 <= port <= 65535:
        parser.error("PORT must be between 1 and 65535")
    store = Store(ROOT / "data" / "classes.sqlite")
    with Server((host, port), store) as server:
        print(f"Campus task server: http://{host}:{port} (Ctrl+C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
