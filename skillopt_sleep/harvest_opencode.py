"""SkillOpt-Sleep OpenCode SQLite session harvesting."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from skillopt_sleep.harvest import _detect_feedback, _is_meta_prompt, _project_matches
from skillopt_sleep.staging import redact_secrets
from skillopt_sleep.types import SessionDigest


def _iso(milliseconds: int) -> str:
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).isoformat().replace("+00:00", "Z")


def _json(value: str) -> dict[str, Any]:
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.replace("\x00", "").strip()
    if not text or _is_meta_prompt(text):
        return ""
    return str(redact_secrets(text))


def harvest_opencode(
    db_path: str,
    *,
    scope: Any = "all",
    invoked_project: str = "",
    since_iso: Optional[str] = None,
    limit: int = 0,
) -> list[SessionDigest]:
    digests: list[SessionDigest] = []
    path = os.path.abspath(os.path.expanduser(db_path))
    if not os.path.isfile(path):
        return digests
    try:
        connection = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True, timeout=0.1)
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """SELECT s.id, s.directory, p.worktree, s.time_created, s.time_updated
               FROM session AS s JOIN project AS p ON p.id = s.project_id
               WHERE s.parent_id IS NULL ORDER BY s.time_updated DESC"""
        ).fetchall()
        for row in rows:
            project = row["directory"] or row["worktree"] or ""
            ended = _iso(row["time_updated"])
            if not _project_matches(project, scope, invoked_project) or since_iso and ended < since_iso:
                continue
            prompts: list[str] = []
            finals: list[str] = []
            tools: list[str] = []
            feedback: list[str] = []
            messages = connection.execute(
                "SELECT id, data FROM message WHERE session_id = ? ORDER BY time_created, id", (row["id"],)
            ).fetchall()
            for message in messages:
                metadata = _json(message["data"])
                role = metadata.get("role")
                if role not in {"user", "assistant"} or metadata.get("synthetic") is True:
                    continue
                parts = connection.execute(
                    "SELECT data FROM part WHERE session_id = ? AND message_id = ? ORDER BY time_created, id",
                    (row["id"], message["id"]),
                ).fetchall()
                for part_row in parts:
                    part = _json(part_row["data"])
                    part_type = part.get("type")
                    if part_type == "tool":
                        tool = part.get("tool")
                        if isinstance(tool, str) and tool and tool not in tools:
                            tools.append(tool)
                    elif part_type == "text" and part.get("synthetic") is not True:
                        text = _clean_text(part.get("text"))
                        if not text:
                            continue
                        if role == "user":
                            prompts.append(text)
                            feedback.extend(_detect_feedback(text))
                        else:
                            finals.append(text)
            if prompts or finals or tools:
                digests.append(SessionDigest(
                    session_id=row["id"], project=project, started_at=_iso(row["time_created"]), ended_at=ended,
                    user_prompts=prompts, assistant_finals=finals[-5:], tools_used=tools,
                    feedback_signals=feedback, n_user_turns=len(prompts), n_assistant_turns=len(finals),
                    raw_path=path,
                ))
                if limit and len(digests) >= limit:
                    break
    except (sqlite3.Error, OSError, ValueError):
        return []
    finally:
        if "connection" in locals():
            connection.close()
    return digests
