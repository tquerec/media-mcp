"""SABnzbd (download client) tools."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from ..client import SabClient
from ._common import DESTRUCTIVE, READ, WRITE, pick


PRIORITIES = {"force": 2, "high": 1, "normal": 0, "low": -1, "paused": -2}
Priority = Literal["force", "high", "normal", "low", "paused"]


def _ids(ids: list[str]) -> str:
    if not ids:
        raise ToolError("Pass at least one job id")
    return ",".join(ids)


def register(server: MCPServer, client: SabClient, read_only: bool) -> None:

    @server.tool(name="sabnzbd_status", annotations=READ,
                 description="Current SABnzbd status: paused or downloading, speed, time left, disk space, "
                             "and the active queue.")
    async def status(limit: int = 20) -> dict[str, Any]:
        q = (await client.call("queue", limit=limit)).get("queue", {})
        return {
            "status": q.get("status"),
            "paused": q.get("paused"),
            "speed": q.get("speed"),
            "size_left": q.get("sizeleft"),
            "time_left": q.get("timeleft"),
            "queue_count": q.get("noofslots_total"),
            "disk_free_gb": q.get("diskspace1"),
            "speed_limit": q.get("speedlimit"),
            "items": [{
                "id": s.get("nzo_id"), "name": s.get("filename"), "status": s.get("status"),
                "category": s.get("cat"), "priority": s.get("priority"), "progress_pct": s.get("percentage"),
                "size": s.get("size"), "size_left": s.get("sizeleft"), "time_left": s.get("timeleft"),
            } for s in q.get("slots", [])],
        }

    @server.tool(name="sabnzbd_history", annotations=READ,
                 description="Recently finished or failed SABnzbd downloads.")
    async def history(limit: int = 20, failed_only: bool = False) -> dict[str, Any]:
        h = (await client.call("history", limit=limit, failed_only=1 if failed_only else None)).get("history", {})
        return {
            "total": h.get("noofslots"),
            "items": [{
                "id": s.get("nzo_id"),
                **pick(s, "name", "status", "category", "size", "fail_message"),
                "completed": s.get("completed"),
            } for s in h.get("slots", [])],
        }

    @server.tool(name="sabnzbd_warnings", annotations=READ,
                 description="Current SABnzbd warnings and errors.")
    async def warnings() -> list[Any]:
        return (await client.call("warnings")).get("warnings", [])

    @server.tool(name="sabnzbd_categories", annotations=READ,
                 description="SABnzbd categories (used by sabnzbd_add_url and sabnzbd_set_category).")
    async def categories() -> list[str]:
        return (await client.call("get_cats")).get("categories", [])

    if read_only:
        return

    @server.tool(name="sabnzbd_pause", annotations=WRITE,
                 description="Pause the whole SABnzbd queue, optionally for a number of minutes.")
    async def pause(minutes: int | None = None) -> dict[str, Any]:
        if minutes:
            await client.call("config", name="set_pause", value=minutes)
        else:
            await client.call("pause")
        return {"paused": True, "minutes": minutes}

    @server.tool(name="sabnzbd_resume", annotations=WRITE,
                 description="Resume the SABnzbd queue.")
    async def resume() -> dict[str, Any]:
        await client.call("resume")
        return {"paused": False}

    @server.tool(name="sabnzbd_add_url", annotations=WRITE,
                 description="Add an NZB to SABnzbd by URL. Optionally set the job name, category and priority.")
    async def add_url(url: str, name: str | None = None, category: str | None = None,
                      priority: Priority | None = None) -> dict[str, Any]:
        data = await client.call("addurl", name=url, nzbname=name, cat=category,
                                 priority=PRIORITIES[priority] if priority else None)
        return {"added": True, "ids": data.get("nzo_ids", [])}

    @server.tool(name="sabnzbd_pause_jobs", annotations=WRITE,
                 description="Pause specific queue jobs (ids from sabnzbd_status); the rest keep downloading.")
    async def pause_jobs(ids: list[str]) -> dict[str, Any]:
        await client.call("queue", name="pause", value=_ids(ids))
        return {"paused": ids}

    @server.tool(name="sabnzbd_resume_jobs", annotations=WRITE,
                 description="Resume specific paused queue jobs (ids from sabnzbd_status).")
    async def resume_jobs(ids: list[str]) -> dict[str, Any]:
        await client.call("queue", name="resume", value=_ids(ids))
        return {"resumed": ids}

    @server.tool(name="sabnzbd_set_priority", annotations=WRITE,
                 description="Change a queue job's priority (id from sabnzbd_status). 'force' starts it even "
                             "when the queue is paused.")
    async def set_priority(id: str, priority: Priority) -> dict[str, Any]:
        data = await client.call("queue", name="priority", value=id, value2=PRIORITIES[priority])
        return {"id": id, "priority": priority, "position": data.get("position")}

    @server.tool(name="sabnzbd_move_job", annotations=WRITE,
                 description="Move a queue job to a position in the queue (0 = top).")
    async def move_job(id: str, position: int) -> dict[str, Any]:
        data = await client.call("switch", value=id, value2=position)
        return {"id": id, "position": (data.get("result") or {}).get("position", position)}

    @server.tool(name="sabnzbd_set_category", annotations=WRITE,
                 description="Change a queue job's category (see sabnzbd_categories); this also changes "
                             "where it is post-processed and which *arr app picks it up.")
    async def set_category(id: str, category: str) -> dict[str, Any]:
        await client.call("change_cat", value=id, value2=category)
        return {"id": id, "category": category}

    @server.tool(name="sabnzbd_set_speed_limit", annotations=WRITE,
                 description="Limit SABnzbd's download speed: a percentage of the configured line speed "
                             "(e.g. '50') or an absolute rate (e.g. '5M', '800K'). '100' or '' removes the limit.")
    async def set_speed_limit(limit: str) -> dict[str, Any]:
        await client.call("config", name="speedlimit", value=limit.strip().rstrip("%") or "100")
        return {"speed_limit": limit or "none"}

    @server.tool(name="sabnzbd_retry", annotations=WRITE,
                 description="Retry failed downloads from history (ids from sabnzbd_history with "
                             "failed_only=true), or every failed job with all_failed=true.")
    async def retry(ids: list[str] | None = None, all_failed: bool = False) -> dict[str, Any]:
        if all_failed:
            await client.call("retry_all")
            return {"retried": "all"}
        if not ids:
            raise ToolError("Pass job ids or all_failed=true")
        for nzo in ids:
            await client.call("retry", value=nzo)
        return {"retried": ids}

    @server.tool(name="sabnzbd_delete_jobs", annotations=DESTRUCTIVE,
                 description="Delete jobs from the SABnzbd queue (ids from sabnzbd_status). Partly downloaded "
                             "files are kept unless delete_files=true. The *arr app that sent the job may "
                             "grab it again; use *_queue_remove with blocklist=true to stop that.")
    async def delete_jobs(ids: list[str], delete_files: bool = False) -> dict[str, Any]:
        await client.call("queue", name="delete", value=_ids(ids), del_files=1 if delete_files else 0)
        return {"deleted": ids, "files_deleted": delete_files}

    @server.tool(name="sabnzbd_delete_history", annotations=DESTRUCTIVE,
                 description="Remove entries from SABnzbd history: specific ids (from sabnzbd_history), or "
                             "clear='failed' / 'completed' / 'all'. delete_files=true also deletes the files "
                             "of failed jobs. Completed downloads already imported are not touched on disk.")
    async def delete_history(ids: list[str] | None = None,
                             clear: Literal["failed", "completed", "all"] | None = None,
                             delete_files: bool = False) -> dict[str, Any]:
        if bool(ids) == bool(clear):
            raise ToolError("Pass either ids or clear, not both")
        value = clear or ",".join(ids or [])
        await client.call("history", name="delete", value=value, del_files=1 if delete_files else 0)
        return {"deleted": clear or ids, "files_deleted": delete_files}
