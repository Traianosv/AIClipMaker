"""MCP server: use AI Clip Maker from Claude Code, Claude Desktop, Cursor or any other MCP client.

It is a thin client of the app's local REST API, so the app must be running (./run.sh). Run it with:

    .venv/bin/python -m app.mcp_server        (from the backend/ folder; stdio transport)

Tools: make_clips, project_status, list_projects, list_clips, clip_transcript, export_clips.
Posting to social media is deliberately not exposed: publishing stays a click in the app.
Set CLIPMAKER_API_URL if the API is not on http://localhost:8000.
"""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import Literal

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

API = os.environ.get("CLIPMAKER_API_URL", "http://localhost:8000").rstrip("/")
APP = os.environ.get("CLIPMAKER_APP_URL", "http://localhost:3000").rstrip("/")

server = MCPServer(
    name="ai-clip-maker",
    title="AI Clip Maker",
    instructions=(
        "Turns a long video (local file or YouTube link) into ranked, captioned 9:16 clips for TikTok, Shorts and Reels. "
        "Typical flow: make_clips -> project_status (repeat until done; it can wait) -> list_clips -> export_clips. "
        "Only use videos the user owns or has permission to use, and ask them to confirm that before make_clips."
    ),
)


class ClipMakerError(ToolError):
    """An expected failure: the client sees this message, and the server logs no traceback."""


async def _call(method: str, path: str, **kw) -> object:
    try:
        async with httpx.AsyncClient(base_url=API, timeout=60) as c:
            r = await c.request(method, path, **kw)
    except httpx.ConnectError:
        raise ClipMakerError(f"AI Clip Maker is not running at {API}. Start it with ./run.sh in the project folder.")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text[:300]
        raise ClipMakerError(f"{detail or r.reason_phrase} (HTTP {r.status_code})")
    return r.json()


def _summary(job: dict) -> dict:
    src = job.get("source") or {}
    out = {"project_id": job["id"], "video": src.get("name"), "status": job["status"],
           "stage": job.get("stage"), "progress_percent": round(100 * float(job.get("overall") or job.get("progress") or 0)),
           "open_in_app": f"{APP}/#/jobs/{job['id']}"}
    if job.get("message"):
        out["message"] = job["message"]
    if job.get("error"):
        out["error"] = job["error"]
    return out


@server.tool(annotations=ToolAnnotations(title="Make clips from a video", destructiveHint=False, openWorldHint=True))
async def make_clips(
    video: str,
    i_own_this_video: bool,
    content: Literal["talk", "gaming"] = "talk",
    language: Literal["auto", "en", "el"] = "auto",
    caption_language: Literal["source", "en", "el"] = "source",
    clip_length: Literal["punchy", "standard", "story", "auto"] = "standard",
    max_clips: int = 5,
    topic: str | None = None,
    caption_style: Literal["bold_pop", "clean_pro", "podcast", "minimal"] = "bold_pop",
    private: bool = False,
) -> dict:
    """Start a project: find, score and caption the best short clips in a long video.

    video: absolute path to a local MP4/MOV/MKV/WebM file, or a YouTube URL.
    i_own_this_video: must be true; confirm with the user that they own the video or have written permission.
    content: "talk" for podcasts and interviews, "gaming" for game streams (finds hype moments).
    language: spoken language, or "auto". caption_language: "source" keeps the spoken language.
    clip_length: punchy 10-20 s, standard 15-45 s, story 30-90 s, or auto. max_clips: 1-10.
    topic: optional, e.g. "pricing" to prefer moments about it. private: local models only, nothing leaves the computer.
    Returns a project_id; processing takes a few minutes, so follow up with project_status."""
    if not i_own_this_video:
        raise ClipMakerError("Ask the user to confirm they own this video or have permission to use it, then pass i_own_this_video=true.")
    v = video.strip()
    is_url = bool(re.match(r"https?://", v))
    body = {"youtube_url": v} if is_url else {"local_path": str(Path(v).expanduser())}
    src = await _call("POST", "/v1/sources", json={**body, "rights_attested": True})
    job = await _call("POST", f"/v1/sources/{src['id']}/analyze", json={
        "language": language, "caption_lang": caption_language, "length_preset": clip_length,
        "max_clips": max(1, min(10, int(max_clips))), "topic": topic, "caption_style": caption_style,
        "private": private, "content": content})
    return _summary(await _call("GET", f"/v1/jobs/{job['id']}"))


@server.tool(annotations=ToolAnnotations(title="Make a video from a script", destructiveHint=False, openWorldHint=True))
async def make_video_from_script(
    script: str,
    voice: str | None = None,
    caption_style: Literal["bold_pop", "clean_pro", "podcast", "minimal"] = "bold_pop",
) -> dict:
    """Start a project that turns a script into one narrated vertical video with stock footage and captions.

    script: only the words the narrator says, in English or Greek, up to 2600 characters (about 3 minutes).
    voice: a voice id such as "gemini:Kore" or "gemini:Puck"; leave out for the default.
    Returns a project_id; it takes a minute or two, so follow up with project_status, then list_clips and export_clips."""
    if not voice:
        greek = any("\u0370" <= c <= "\u03ff" for c in script)
        fits = [v["id"] for v in await _call("GET", "/v1/voices") if ("el" if greek else "en") in v["langs"]]
        if not fits:
            raise ClipMakerError("No voice is available. The user can add a free Google Gemini key in the app's Settings.")
        voice = fits[0]
    job = await _call("POST", "/v1/scripts", json={"script": script, "voice": voice, "caption_style": caption_style})
    return _summary(await _call("GET", f"/v1/jobs/{job['id']}"))


@server.tool(annotations=ToolAnnotations(title="Project progress", readOnlyHint=True))
async def project_status(project_id: str, wait_seconds: int = 0) -> dict:
    """Progress of a project. wait_seconds (0-120): wait up to this long for it to finish before answering."""
    deadline = asyncio.get_running_loop().time() + max(0, min(120, int(wait_seconds)))
    while True:
        job = await _call("GET", f"/v1/jobs/{project_id}")
        if job["status"] in ("done", "failed", "needs_file") or asyncio.get_running_loop().time() >= deadline:
            out = _summary(job)
            if job["status"] == "done":
                out["next"] = "Call list_clips to see the ranked clips."
            return out
        await asyncio.sleep(3)


@server.tool(annotations=ToolAnnotations(title="List projects", readOnlyHint=True))
async def list_projects() -> list[dict]:
    """The 50 most recent projects, newest first."""
    return [_summary(j) for j in await _call("GET", "/v1/jobs")]


@server.tool(annotations=ToolAnnotations(title="List clips", readOnlyHint=True))
async def list_clips(project_id: str) -> list[dict]:
    """The ranked clips of a finished project: score (0-100), title, hook, why it works, risks and hashtags."""
    out = []
    for c in await _call("GET", f"/v1/jobs/{project_id}/clips"):
        m = c.get("meta") or {}
        out.append({"rank": c.get("rank"), "clip_id": c["id"], "score": m.get("total"), "title": m.get("title"),
                    "hook": m.get("hook_line"), "duration_s": c.get("duration_s"),
                    "source_range": f"{c['start']:.1f}-{c['end']:.1f} s", "why": m.get("why"),
                    "risks": m.get("risks") or [], "hashtags": m.get("hashtags") or [],
                    "edit_in_app": f"{APP}/#/clips/{c['id']}"})
    return out


@server.tool(annotations=ToolAnnotations(title="Clip transcript", readOnlyHint=True))
async def clip_transcript(clip_id: str) -> dict:
    """The words spoken in a clip, as plain text."""
    c = await _call("GET", f"/v1/clips/{clip_id}")
    words = [w["text"] for w in c.get("words") or [] if not w.get("cut")]
    return {"clip_id": clip_id, "title": (c.get("meta") or {}).get("title"), "text": " ".join(words)}


async def _download(rid: str, kind: str, folder: Path) -> str:
    async with httpx.AsyncClient(base_url=API, timeout=300) as c:
        async with c.stream("GET", f"/v1/renders/{rid}/download", params={"kind": kind}) as r:
            if r.status_code >= 400:
                raise ClipMakerError(f"Download failed (HTTP {r.status_code}).")
            m = re.search(r'filename="?([^";]+)"?', r.headers.get("content-disposition", ""))
            name = Path(m.group(1) if m else f"{rid}.{kind}").name
            dest = folder / name
            with open(dest, "wb") as f:
                async for chunk in r.aiter_bytes():
                    f.write(chunk)
    return str(dest)


@server.tool(annotations=ToolAnnotations(title="Export clips", destructiveHint=False))
async def export_clips(clip_ids: list[str], resolution: Literal[720, 1080, 1440, 2160] = 1080,
                       save_to: str | None = None, wait_seconds: int = 300) -> dict:
    """Render clips to MP4 with burned-in captions and save them, each with its posting kit (ZIP: video, captions,
    cover, titles, hashtags, descriptions). save_to: a folder (default: the app's export folder, else
    ~/Downloads/AI Clip Maker). Waits up to wait_seconds (max 600); clips still rendering are listed, and calling
    again with the same clips collects them without rendering twice."""
    if not clip_ids:
        raise ClipMakerError("Pass at least one clip_id (see list_clips).")
    settings = await _call("GET", "/v1/settings")
    folder = Path(save_to or settings.get("export_dir") or Path.home() / "Downloads" / "AI Clip Maker").expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    by_job: dict[str, list[str]] = {}
    for cid in dict.fromkeys(clip_ids):
        by_job.setdefault((await _call("GET", f"/v1/clips/{cid}"))["job_id"], []).append(cid)
    renders = []
    for jid, cids in by_job.items():
        renders += await _call("POST", f"/v1/jobs/{jid}/export", json={"clip_ids": cids, "height": int(resolution)})
    ids = [r["id"] for r in renders]
    deadline = asyncio.get_running_loop().time() + max(0, min(600, int(wait_seconds)))
    while True:
        status = await _call("GET", "/v1/renders", params={"ids": ",".join(ids)})
        if all(r["status"] in ("done", "failed") for r in status) or asyncio.get_running_loop().time() >= deadline:
            break
        await asyncio.sleep(3)
    saved, pending, failed = [], [], []
    for r in status:
        if r["status"] == "done":
            saved.append({"clip_id": r["clip_id"], "video": await _download(r["id"], "mp4", folder),
                          "posting_kit": await _download(r["id"], "kit", folder)})
        elif r["status"] == "failed":
            failed.append({"clip_id": r["clip_id"], "error": r.get("error")})
        else:
            pending.append({"clip_id": r["clip_id"], "progress_percent": round(100 * float(r.get("progress") or 0))})
    out: dict = {"folder": str(folder), "saved": saved}
    if pending:
        out["still_rendering"] = pending
        out["next"] = "Call export_clips again with the same clip_ids to collect these."
    if failed:
        out["failed"] = failed
    return out


# ---- setup help for the Settings page (used by the REST API, not by MCP clients) ----

TOOL_NAMES = ["make_clips", "make_video_from_script", "project_status", "list_projects", "list_clips", "clip_transcript", "export_clips"]


def launch_command() -> tuple[str, str]:
    """The Python interpreter and script an MCP client should start: absolute paths of this install."""
    import sys
    here = Path(__file__).resolve()
    venv_py = here.parents[2] / ".venv" / "bin" / "python"
    return str(venv_py if venv_py.exists() else Path(sys.executable)), str(here)


def setup_info() -> dict:
    import json
    import shlex
    py, script = launch_command()
    env = {"CLIPMAKER_API_URL": API} if API != "http://localhost:8000" else {}
    entry = {"command": py, "args": [script], **({"env": env} if env else {})}
    return {
        "python": py, "script": script, "tools": TOOL_NAMES,
        "claude_code": f"claude mcp add ai-clip-maker -- {shlex.quote(py)} {shlex.quote(script)}",
        "json_config": json.dumps({"mcpServers": {"ai-clip-maker": entry}}, indent=2),
    }


async def self_test(timeout: float = 30) -> dict:
    """Start the server the way an MCP client does (stdio), list its tools and ask the app for its projects."""
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
    py, script = launch_command()

    async def go() -> dict:
        params = StdioServerParameters(command=py, args=[script], env={**os.environ, "CLIPMAKER_API_URL": API})
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                tools = [t.name for t in (await s.list_tools()).tools]
                res = await s.call_tool("list_projects", {})
                if res.is_error:
                    text = "".join(getattr(c, "text", "") for c in res.content)
                    return {"ok": False, "message": text[:300]}
                return {"ok": True, "message": f"Works: {len(tools)} tools, connected to the app."}
    try:
        return await asyncio.wait_for(go(), timeout)
    except Exception as e:   # noqa: BLE001 - report any start-up problem to the user
        return {"ok": False, "message": f"Could not start the MCP server: {type(e).__name__}: {str(e)[:200]}"}


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
