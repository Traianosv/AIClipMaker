"""MCP server: the tools it offers and the guard rails, without a running app."""
import asyncio

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from app import mcp_server


def run(coro):
    return asyncio.run(coro)


def test_tools_offered_and_no_posting():
    names = {t.name for t in run(mcp_server.server.list_tools())}
    assert names == {"make_clips", "make_video_from_script", "project_status", "list_projects", "list_clips", "clip_transcript", "export_clips"}
    assert not any("post" in n for n in names)          # publishing stays a click in the app


def test_make_clips_requires_rights_confirmation():
    with pytest.raises(ToolError, match="own this video"):
        run(mcp_server.make_clips(video="/tmp/x.mp4", i_own_this_video=False))


def test_clear_error_when_app_is_not_running(monkeypatch):
    monkeypatch.setattr(mcp_server, "API", "http://127.0.0.1:9")      # nothing listens there
    with pytest.raises(ToolError, match="not running"):
        run(mcp_server.list_projects())


def test_summary_shape():
    s = mcp_server._summary({"id": "job_1", "status": "running", "stage": "director", "overall": 0.42,
                             "source": {"name": "talk.mp4"}, "error": None, "message": None})
    assert s["project_id"] == "job_1" and s["progress_percent"] == 42 and s["video"] == "talk.mp4"
    assert s["open_in_app"].endswith("/#/jobs/job_1") and "error" not in s


def test_setup_info_has_real_quoted_paths_and_matches_tools():
    import json
    import shlex
    info = mcp_server.setup_info()
    assert info["script"].endswith("backend/app/mcp_server.py")
    assert shlex.split(info["claude_code"])[-2:] == [info["python"], info["script"]]      # survives spaces in paths
    cfg = json.loads(info["json_config"])["mcpServers"]["ai-clip-maker"]
    assert cfg == {"command": info["python"], "args": [info["script"]]}
    assert set(info["tools"]) == {t.name for t in run(mcp_server.server.list_tools())}
