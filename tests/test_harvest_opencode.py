import json
import sqlite3
from argparse import Namespace

from skillopt_sleep.__main__ import _cfg_from_args
from skillopt_sleep.harvest_opencode import harvest_opencode
from skillopt_sleep.harvest_sources import harvest_for_config


def _database(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE project (id TEXT PRIMARY KEY, worktree TEXT);
        CREATE TABLE session (id TEXT PRIMARY KEY, project_id TEXT, parent_id TEXT, directory TEXT,
                              time_created INTEGER, time_updated INTEGER);
        CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT);
        CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, time_created INTEGER, data TEXT);
    """)
    db.execute("INSERT INTO project VALUES (?, ?)", ("p", "/repo"))
    return db


def _session(db, session_id="s", parent=None, project="/repo", updated=2000):
    db.execute("INSERT INTO session VALUES (?, ?, ?, ?, ?, ?)", (session_id, "p", parent, project, 1000, updated))


def _message(db, message_id, session_id, role, parts, synthetic=False):
    db.execute(
        "INSERT INTO message VALUES (?, ?, ?, ?)",
        (message_id, session_id, 1, json.dumps({"role": role, "synthetic": synthetic})),
    )
    for index, part in enumerate(parts):
        db.execute(
            "INSERT INTO part VALUES (?, ?, ?, ?, ?)",
            (f"{message_id}-{index}", message_id, session_id, index, part if isinstance(part, str) else json.dumps(part)),
        )


def test_scope_filtering_redaction_tools_and_malformed_json(tmp_path):
    path = tmp_path / "opencode.db"
    db = _database(path)
    _session(db)
    _message(db, "u", "s", "user", [{"type": "text", "text": "Fix token sk-abcdefghijklmnopqrstuvwxyz"}])
    _message(db, "a", "s", "assistant", [
        {"type": "reasoning", "text": "secret thought"},
        {"type": "text", "text": "Done"},
        {"type": "tool", "tool": "bash", "state": {"input": {"password": "secret"}}},
        "{bad",
    ])
    _message(db, "system", "s", "system", [{"type": "text", "text": "control"}])
    _message(db, "synthetic", "s", "user", [{"type": "text", "text": "generated"}], synthetic=True)
    db.commit()
    db.close()

    assert harvest_opencode(str(path), scope="invoked", invoked_project="/other") == []
    digest = harvest_opencode(str(path), scope="invoked", invoked_project="/repo")[0]
    assert digest.user_prompts == ["Fix token [REDACTED]"]
    assert digest.assistant_finals == ["Done"]
    assert digest.tools_used == ["bash"]
    assert "secret" not in json.dumps(digest.to_dict())


def test_child_exclusion_time_limit_and_tool_only_session(tmp_path):
    path = tmp_path / "opencode.db"
    db = _database(path)
    _session(db, "old", updated=1000)
    _session(db, "new", updated=3000)
    _session(db, "child", parent="new", updated=4000)
    _message(db, "old-u", "old", "user", [{"type": "text", "text": "old"}])
    _message(db, "new-a", "new", "assistant", [{"type": "tool", "tool": "read"}])
    _message(db, "child-u", "child", "user", [{"type": "text", "text": "child"}])
    db.commit()
    db.close()

    digests = harvest_opencode(str(path), since_iso="1970-01-01T00:00:02Z", limit=1)
    assert [(item.session_id, item.tools_used) for item in digests] == [("new", ["read"])]


def test_missing_malformed_and_routing_config(tmp_path):
    assert harvest_opencode(str(tmp_path / "missing.db")) == []
    malformed = tmp_path / "malformed.db"
    malformed.write_text("not sqlite")
    assert harvest_opencode(str(malformed)) == []

    args = Namespace(project="", scope="", backend="", model="", codex_path="", claude_home="", codex_home="",
                     opencode_db=str(malformed), source="opencode", lookback_hours=None, edit_budget=0, preferences="",
                     max_sessions=0, max_tasks=0, target_skill_path="", progress=False, auto_adopt=False)
    cfg = _cfg_from_args(args)
    assert cfg.transcript_source == "opencode"
    assert cfg.opencode_db == str(malformed)
    assert harvest_for_config(cfg) == []
