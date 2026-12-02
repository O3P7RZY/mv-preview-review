import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path


def json_text(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Store:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.database = self.directory / "review.sqlite3"
        with closing(sqlite3.connect(self.database, timeout=10)) as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript("""
                CREATE TABLE IF NOT EXISTS edits (
                    project TEXT, scope TEXT, target TEXT, body TEXT NOT NULL,
                    PRIMARY KEY (project, scope, target)
                );
                CREATE TABLE IF NOT EXISTS focus (
                    project TEXT PRIMARY KEY, body TEXT NOT NULL, at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL,
                    kind TEXT NOT NULL, body TEXT NOT NULL, at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_by_project ON events(project, seq);
                CREATE TABLE IF NOT EXISTS publications (
                    project TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY (project, id)
                );
                CREATE TABLE IF NOT EXISTS custom_projects (
                    id TEXT PRIMARY KEY, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS watch_directories (
                    project TEXT, path TEXT, PRIMARY KEY (project, path)
                );
                CREATE TABLE IF NOT EXISTS audio_choices (
                    project TEXT PRIMARY KEY, body TEXT NOT NULL
                );
            """)

    @contextmanager
    def connect(self, write=False):
        con = sqlite3.connect(self.database, timeout=10)
        con.row_factory = sqlite3.Row
        try:
            with con:
                con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield con
        finally:
            con.close()

    @staticmethod
    def _event(con, project, kind, body):
        con.execute("INSERT INTO events(project,kind,body,at) VALUES(?,?,?,?)",
                    (project, kind, json_text(body), now()))

    @staticmethod
    def _focus(con, project, focus):
        con.execute("INSERT OR REPLACE INTO focus VALUES(?,?,?)", (project, json_text(focus), now()))

    def focus(self, project, focus, handoff=False):
        with self.connect(write=True) as con:
            self._focus(con, project, focus)
            if handoff:
                self._event(con, project, "handoff", focus)

    def edit(self, project, scope, target, fields, meta, focus):
        with self.connect(write=True) as con:
            row = con.execute("SELECT body FROM edits WHERE project=? AND scope=? AND target=?",
                              (project, scope, target)).fetchone()
            before = json.loads(row["body"]) if row else None
            after = None if fields is None else {**(before or {}), **fields, "target": meta}
            if after != before:
                if after is None:
                    con.execute("DELETE FROM edits WHERE project=? AND scope=? AND target=?", (project, scope, target))
                else:
                    con.execute("INSERT OR REPLACE INTO edits VALUES(?,?,?,?)",
                                (project, scope, target, json_text(after)))
                self._event(con, project, "edit",
                            {"scope": scope, "key": target, "before": before, "after": after, "focus": focus})
            self._focus(con, project, focus)
            return after

    def add_project(self, project):
        with self.connect(write=True) as con:
            con.execute("INSERT INTO custom_projects VALUES(?,?)", (project["id"], json_text(project)))

    def projects(self):
        with self.connect() as con:
            return [json.loads(row["body"]) for row in con.execute("SELECT body FROM custom_projects ORDER BY rowid")]

    def add_watch(self, project, folder):
        with self.connect(write=True) as con:
            con.execute("INSERT OR IGNORE INTO watch_directories VALUES(?,?)", (project, str(folder)))

    def audio_choice(self, project):
        with self.connect() as con:
            row = con.execute("SELECT body FROM audio_choices WHERE project=?", (project,)).fetchone()
            return json.loads(row["body"]) if row else {"mode": "auto", "path": None}

    def set_audio(self, project, choice):
        with self.connect(write=True) as con:
            old = con.execute("SELECT body FROM audio_choices WHERE project=?", (project,)).fetchone()
            before = json.loads(old["body"]) if old else {"mode": "auto", "path": None}
            if choice != before:
                con.execute("INSERT OR REPLACE INTO audio_choices VALUES(?,?)", (project, json_text(choice)))
                self._event(con, project, "audio", {"before": before, "after": choice})

    def watches(self, project):
        with self.connect() as con:
            return [row["path"] for row in con.execute("SELECT path FROM watch_directories WHERE project=?", (project,))]

    def publications(self, project):
        with self.connect() as con:
            return [json.loads(row["body"]) for row in
                    con.execute("SELECT body FROM publications WHERE project=?", (project,))]

    def publish(self, project, clip):
        with self.connect(write=True) as con:
            old = con.execute("SELECT body FROM publications WHERE project=? AND id=?",
                              (project, clip["id"])).fetchone()
            if old and json.loads(old["body"]) == clip:
                return
            con.execute("INSERT OR REPLACE INTO publications VALUES(?,?,?)",
                        (project, clip["id"], json_text(clip)))
            self._event(con, project, "version", clip)

    def record_version(self, project, version):
        with self.connect(write=True) as con:
            self._event(con, project, "version-detected", version)

    def commit_timeline_edit(self, project, details, rewrite, save):
        with self.connect(write=True) as con:
            rows = con.execute("SELECT target,body FROM edits WHERE project=? AND scope='timeline'", (project,))
            before = {row["target"]: json.loads(row["body"]) for row in rows}
            after = rewrite(before)
            affected = []
            for key, patch in after.items():
                if patch != before.get(key):
                    con.execute("INSERT OR REPLACE INTO edits VALUES(?,?,?,?)",
                                (project, "timeline", key, json_text(patch)))
                    affected.append(key)
            for key in before.keys() - after.keys():
                con.execute("DELETE FROM edits WHERE project=? AND scope='timeline' AND target=?", (project, key))
                affected.append(key)
            self._event(con, project, "timeline-edit", {**details, "affectedPatches": affected})
            save()
        return after

    def read(self, project=None, after=None):
        with self.connect() as con:
            if project is None:
                row = con.execute("SELECT project FROM focus ORDER BY rowid DESC LIMIT 1").fetchone()
                if row is None:
                    row = con.execute("SELECT project FROM events ORDER BY seq DESC LIMIT 1").fetchone()
                project = row["project"] if row else None
            focus = con.execute("SELECT body,at FROM focus WHERE project=?", (project,)).fetchone()
            edits = {}
            for row in con.execute("SELECT scope,target,body FROM edits WHERE project=? ORDER BY scope,target", (project,)):
                edits.setdefault(row["scope"], {})[row["target"]] = json.loads(row["body"])
            if after is None:
                rows = reversed(con.execute("SELECT * FROM events WHERE project=? ORDER BY seq DESC LIMIT 12",
                                            (project,)).fetchall())
            else:
                rows = con.execute("SELECT * FROM events WHERE project=? AND seq>? ORDER BY seq", (project, after))
            events = [{"seq": row["seq"], "kind": row["kind"], "at": row["at"], **json.loads(row["body"])}
                      for row in rows]
            handoff = con.execute("SELECT seq,body,at FROM events WHERE project=? AND kind='handoff' ORDER BY seq DESC LIMIT 1",
                                  (project,)).fetchone()
            revision = con.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE project=?", (project,)).fetchone()[0]
            soundtrack = con.execute("SELECT body FROM audio_choices WHERE project=?", (project,)).fetchone()
            return {"project": project, "revision": revision, "focus": json.loads(focus["body"]) if focus else None,
                    "focusedAt": focus["at"] if focus else None, "edits": edits, "events": events,
                    "latestHandoff": {"seq": handoff["seq"], "at": handoff["at"], **json.loads(handoff["body"])} if handoff else None,
                    "audio": json.loads(soundtrack["body"]) if soundtrack else {"mode": "auto", "path": None}}

    def save_asset(self, project, data, suffix, kind="assets"):
        identifier = hashlib.sha256(data).hexdigest() + suffix
        folder = self.directory / kind / project
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / identifier
        if not path.is_file():
            self.atomic_bytes(path, data)
        return path

    @staticmethod
    def atomic_bytes(path, data):
        import os
        import tempfile

        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".writing-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
