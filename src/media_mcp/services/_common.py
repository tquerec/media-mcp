"""Helpers shared by the Sonarr, Radarr and Lidarr tool groups."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from ..client import ArrClient

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False,
                              open_world_hint=False)


def gib(size: int | float | None) -> float | None:
    return None if size is None else round(size / 1024**3, 2)


def pick(obj: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: obj.get(k) for k in keys if obj.get(k) is not None}


def summarize_queue_item(rec: dict[str, Any]) -> dict[str, Any]:
    size = rec.get("size") or 0
    left = rec.get("sizeleft") or 0
    out = pick(rec, "id", "title", "status", "trackedDownloadState", "trackedDownloadStatus",
               "timeleft", "downloadClient", "protocol", "errorMessage")
    out["progress_pct"] = round(100 * (size - left) / size, 1) if size else None
    out["size_gb"] = gib(size)
    msgs = [m for s in rec.get("statusMessages") or [] for m in s.get("messages") or []]
    if msgs:
        out["messages"] = msgs[:5]
    return out


def date_window(days_back: int, days_ahead: int) -> tuple[str, str]:
    today = date.today()
    return ((today - timedelta(days=days_back)).isoformat(),
            (today + timedelta(days=days_ahead)).isoformat())


async def resolve_defaults(client: ArrClient, quality_profile_id: int | None,
                           root_folder_path: str | None) -> tuple[int, str]:
    """Fall back to the first quality profile / root folder when not specified."""
    if quality_profile_id is None:
        profiles = await client.get("/qualityprofile")
        if not profiles:
            raise ToolError("No quality profiles configured")
        quality_profile_id = profiles[0]["id"]
    if root_folder_path is None:
        folders = await client.get("/rootfolder")
        if not folders:
            raise ToolError("No root folders configured")
        root_folder_path = folders[0]["path"]
    return quality_profile_id, root_folder_path


async def run_command(client: ArrClient, name: str, **body: Any) -> dict[str, Any]:
    """Start an *arr background command (search, refresh, ...) and summarize it."""
    cmd = await client.post("/command", {"name": name, **body})
    return pick(cmd or {}, "id", "name", "status")


def quality_name(obj: dict[str, Any] | None) -> str | None:
    return ((obj or {}).get("quality") or {}).get("name")


def media_file(f: dict[str, Any]) -> dict[str, Any]:
    """Summarize a Sonarr episode file or Radarr movie file."""
    media = f.get("mediaInfo") or {}
    out = pick(f, "id", "seasonNumber", "relativePath", "releaseGroup", "qualityCutoffNotMet", "dateAdded")
    out.update({k: v for k, v in {
        "quality": quality_name(f.get("quality")),
        "size_gb": gib(f.get("size")),
        "languages": [lang.get("name") for lang in f.get("languages") or []] or None,
        "resolution": media.get("resolution"),
        "video_codec": media.get("videoCodec"),
        "audio": " ".join(str(x) for x in (media.get("audioCodec"), media.get("audioChannels")) if x) or None,
        "run_time": media.get("runTime"),
        "subtitles": media.get("subtitles") or None,
    }.items() if v is not None})
    return out


def summarize_release(r: dict[str, Any]) -> dict[str, Any]:
    out = pick(r, "guid", "indexerId", "indexer", "title", "protocol", "approved", "seeders", "leechers",
               "customFormatScore")
    out["quality"] = quality_name(r.get("quality"))
    out["size_gb"] = gib(r.get("size"))
    if r.get("ageHours") is not None:
        out["age_days"] = round(r["ageHours"] / 24, 1)
    if r.get("rejections"):
        out["rejections"] = [x if isinstance(x, str) else x.get("reason") for x in r["rejections"]][:3]
    return {k: v for k, v in out.items() if v is not None}


def summarize_releases(releases: list[dict[str, Any]] | None, limit: int,
                       approved_only: bool) -> dict[str, Any]:
    releases = releases or []
    if approved_only:
        releases = [r for r in releases if r.get("approved")]
    ordered = sorted(releases, key=lambda r: not r.get("approved"))
    return {"total": len(releases), "releases": [summarize_release(r) for r in ordered[:limit]]}


@dataclass(frozen=True)
class ArrSpec:
    """How one *arr app names the things the shared tools need."""

    prefix: str                        # tool name prefix, e.g. "sonarr"
    noun: str                          # "series", "movie", "artist"
    id_param: str                      # query/command id key: "seriesId", "movieId", "artistId"
    title_key: str                     # "title" or "artistName"
    include: dict[str, Any]            # include* flags for queue/history
    history_path: str                  # per-item history endpoint
    refresh: Callable[[int | None], tuple[str, dict[str, Any]]]
    rescan: Callable[[int | None], tuple[str, dict[str, Any]]] | None  # None: refresh already rescans
    missing_command: str
    cutoff_command: str
    file_id_key: str                   # id field in rename previews: "episodeFileId" etc.

    @property
    def label(self) -> str:
        return self.prefix.capitalize()


def _history_item(rec: dict[str, Any], spec: ArrSpec) -> dict[str, Any]:
    data = rec.get("data") or {}
    out = pick(rec, "id", "date", "eventType", "sourceTitle", "downloadId")
    out["quality"] = quality_name(rec.get("quality"))
    for key in ("series", "movie", "artist"):
        if item := rec.get(key):
            out[spec.noun] = item.get("title") or item.get("artistName")
    if ep := rec.get("episode"):
        out["episode"] = f"S{ep.get('seasonNumber', 0):02d}E{ep.get('episodeNumber', 0):02d}"
    if al := rec.get("album"):
        out["album"] = al.get("title")
    for k in ("downloadClient", "indexer", "reason", "message", "droppedPath", "importedPath"):
        if data.get(k):
            out[k] = data[k]
    return {k: v for k, v in out.items() if v is not None}


async def bulk_edit(client: ArrClient, spec: ArrSpec, ids: list[int], *, monitored: bool | None,
                    quality_profile_id: int | None, root_folder_path: str | None, move_files: bool,
                    tag_ids: list[int] | None, tags_mode: str, **extra: Any) -> list[dict[str, Any]]:
    """Apply changes to several library items at once via the *arr editor endpoint."""
    if not ids:
        raise ToolError(f"Pass at least one {spec.noun} id")
    body: dict[str, Any] = {f"{spec.id_param}s": ids}
    body.update({k: v for k, v in {
        "monitored": monitored, "qualityProfileId": quality_profile_id, "rootFolderPath": root_folder_path,
        **extra,
    }.items() if v is not None})
    if root_folder_path is not None:
        body["moveFiles"] = move_files
    if tag_ids is not None:
        body.update({"tags": tag_ids, "applyTags": tags_mode})
    if len(body) == 1:
        raise ToolError("Nothing to change: pass at least one setting")
    return await client.put(f"/{spec.noun}/editor", body) or []


def register_common(server: MCPServer, client: ArrClient, spec: ArrSpec, read_only: bool) -> None:
    """Tools every *arr app supports the same way."""
    prefix, label, noun = spec.prefix, spec.label, spec.noun

    @server.tool(name=f"{prefix}_system_status", annotations=READ,
                 description=f"{label} version, uptime info and health checks (e.g. indexers down, "
                             "download client unreachable, disk full, import failures).")
    async def system_status() -> dict[str, Any]:
        status = await client.get("/system/status")
        health = await client.get("/health")
        return {
            "status": pick(status, "appName", "version", "startTime", "osName", "branch"),
            "health": [pick(h, "type", "source", "message", "wikiUrl") for h in health or []],
        }

    @server.tool(name=f"{prefix}_queue", annotations=READ,
                 description=f"Items {label} is currently downloading or importing.")
    async def queue(page_size: int = 50) -> dict[str, Any]:
        data = await client.get("/queue", pageSize=page_size, **spec.include)
        records = data.get("records", []) if isinstance(data, dict) else data or []
        return {"total": data.get("totalRecords", len(records)) if isinstance(data, dict) else len(records),
                "items": [summarize_queue_item(r) for r in records]}

    @server.tool(name=f"{prefix}_quality_profiles", annotations=READ,
                 description=f"List {label} quality profiles (ids are used when adding or editing media).")
    async def quality_profiles() -> list[dict[str, Any]]:
        return [{**pick(p, "id", "name", "upgradeAllowed"),
                 "cutoff": next((i.get("quality", i).get("name") for i in p.get("items") or []
                                 if (i.get("quality") or i).get("id") == p.get("cutoff")), None)}
                for p in await client.get("/qualityprofile")]

    @server.tool(name=f"{prefix}_root_folders", annotations=READ,
                 description=f"List {label} root folders with free space.")
    async def root_folders() -> list[dict[str, Any]]:
        return [{"path": f.get("path"), "free_gb": gib(f.get("freeSpace")), "accessible": f.get("accessible")}
                for f in await client.get("/rootfolder")]

    @server.tool(name=f"{prefix}_disk_space", annotations=READ,
                 description=f"Free and total space on every disk {label} can see.")
    async def disk_space() -> list[dict[str, Any]]:
        return [{**pick(d, "path", "label"), "free_gb": gib(d.get("freeSpace")), "total_gb": gib(d.get("totalSpace"))}
                for d in await client.get("/diskspace") or []]

    @server.tool(name=f"{prefix}_tags", annotations=READ,
                 description=f"List {label} tags (ids are used by {prefix}_edit_{noun}).")
    async def tags() -> list[dict[str, Any]]:
        return [pick(t, "id", "label") for t in await client.get("/tag") or []]

    @server.tool(name=f"{prefix}_indexers", annotations=READ,
                 description=f"List the indexers configured in {label} and whether each is enabled.")
    async def indexers() -> list[dict[str, Any]]:
        return [pick(i, "id", "name", "implementation", "protocol", "priority", "enableRss",
                     "enableAutomaticSearch", "enableInteractiveSearch")
                for i in await client.get("/indexer") or []]

    @server.tool(name=f"{prefix}_download_clients", annotations=READ,
                 description=f"List the download clients configured in {label}.")
    async def download_clients() -> list[dict[str, Any]]:
        return [pick(c, "id", "name", "implementation", "protocol", "enable", "priority")
                for c in await client.get("/downloadclient") or []]

    @server.tool(name=f"{prefix}_import_lists", annotations=READ,
                 description=f"List the import lists {label} uses to add media automatically.")
    async def import_lists() -> list[dict[str, Any]]:
        return [pick(i, "id", "name", "implementation", "enabled", "enableAuto", "enableAutomaticAdd",
                     "rootFolderPath", "qualityProfileId")
                for i in await client.get("/importlist") or []]

    @server.tool(name=f"{prefix}_history", annotations=READ,
                 description=f"Recent {label} activity: grabs, imports, failed downloads, deletions and "
                             f"renames, newest first. Pass item_id (a library {noun} id) for just that {noun}. "
                             "Use the downloadId to match SABnzbd jobs.")
    async def history(page_size: int = 30, item_id: int | None = None) -> dict[str, Any]:
        if item_id is not None:
            records = await client.get(spec.history_path, **{spec.id_param: item_id}, **spec.include) or []
            records = sorted(records, key=lambda r: r.get("date") or "", reverse=True)[:page_size]
            return {"total": len(records), "items": [_history_item(r, spec) for r in records]}
        data = await client.get("/history", pageSize=page_size, sortKey="date", sortDirection="descending",
                                **spec.include)
        return {"total": data.get("totalRecords"), "items": [_history_item(r, spec) for r in data.get("records", [])]}

    @server.tool(name=f"{prefix}_blocklist", annotations=READ,
                 description=f"Releases {label} has blocklisted and will not grab again.")
    async def blocklist(page_size: int = 50) -> dict[str, Any]:
        data = await client.get("/blocklist", pageSize=page_size, sortKey="date", sortDirection="descending")
        return {"total": data.get("totalRecords"), "items": [{
            **pick(b, "id", "date", "sourceTitle", "protocol", "indexer", "message"),
            "quality": quality_name(b.get("quality")),
        } for b in data.get("records", [])]}

    @server.tool(name=f"{prefix}_commands", annotations=READ,
                 description=f"Recent and running {label} background commands (searches, refreshes, renames) "
                             "and their status.")
    async def commands(limit: int = 20) -> list[dict[str, Any]]:
        cmds = sorted(await client.get("/command") or [], key=lambda c: c.get("queued") or "", reverse=True)
        return [pick(c, "id", "name", "status", "queued", "started", "ended", "message", "result")
                for c in cmds[:limit]]

    @server.tool(name=f"{prefix}_rename_preview", annotations=READ,
                 description=f"Show which files of a library {noun} (item_id = {label} id) would be renamed by {prefix}_rename_files "
                             "to match the naming settings.")
    async def rename_preview(item_id: int) -> list[dict[str, Any]]:
        return [pick(r, spec.file_id_key, "existingPath", "newPath")
                for r in await client.get("/rename", **{spec.id_param: item_id}) or []]

    if read_only:
        return

    @server.tool(name=f"{prefix}_queue_remove", annotations=DESTRUCTIVE,
                 description=f"Remove items from the {label} queue by queue id (from {prefix}_queue). "
                             "By default the download is also removed from the download client. "
                             "Set blocklist=true to stop that release being grabbed again; "
                             "a replacement search then starts unless skip_redownload=true.")
    async def queue_remove(ids: list[int], remove_from_client: bool = True, blocklist: bool = False,
                           skip_redownload: bool = False) -> dict[str, Any]:
        if not ids:
            raise ToolError("Pass at least one queue id")
        await client.delete("/queue/bulk", json={"ids": ids}, removeFromClient=remove_from_client,
                            blocklist=blocklist, skipRedownload=skip_redownload)
        return {"removed": ids, "removed_from_client": remove_from_client, "blocklisted": blocklist}

    @server.tool(name=f"{prefix}_blocklist_remove", annotations=DESTRUCTIVE,
                 description=f"Remove entries from the {label} blocklist (ids from {prefix}_blocklist) "
                             "so those releases can be grabbed again.")
    async def blocklist_remove(ids: list[int]) -> dict[str, Any]:
        if not ids:
            raise ToolError("Pass at least one blocklist id")
        await client.delete("/blocklist/bulk", json={"ids": ids})
        return {"removed": ids}

    @server.tool(name=f"{prefix}_grab_release", annotations=WRITE,
                 description=f"Send a specific release from {prefix}_releases to the download client "
                             "(guid and indexerId from that list). Works for rejected releases too.")
    async def grab_release(guid: str, indexer_id: int) -> dict[str, Any]:
        grabbed = await client.post("/release", {"guid": guid, "indexerId": indexer_id})
        return {"grabbed": True, **summarize_release(grabbed or {})}

    @server.tool(name=f"{prefix}_refresh", annotations=WRITE,
                 description=f"Refresh metadata and rescan disk for one library {noun} (by {label} id), "
                             f"or every {noun} if no id is given.")
    async def refresh(item_id: int | None = None) -> dict[str, Any]:
        name, body = spec.refresh(item_id)
        return await run_command(client, name, **body)

    if spec.rescan is not None:
        rescan_spec = spec.rescan

        @server.tool(name=f"{prefix}_rescan", annotations=WRITE,
                     description=f"Rescan disk for files of one library {noun} (by {label} id) without "
                                 "refreshing metadata, or everything if no id is given.")
        async def rescan(item_id: int | None = None) -> dict[str, Any]:
            name, body = rescan_spec(item_id)
            return await run_command(client, name, **body)

    @server.tool(name=f"{prefix}_rename_files", annotations=WRITE,
                 description=f"Rename the files of a library {noun} to match the naming settings "
                             f"(see {prefix}_rename_preview first).")
    async def rename_files(item_id: int) -> dict[str, Any]:
        preview = await client.get("/rename", **{spec.id_param: item_id}) or []
        file_ids = sorted({r[spec.file_id_key] for r in preview if r.get(spec.file_id_key) is not None})
        if not file_ids:
            return {"renamed": 0, "message": "Nothing to rename"}
        cmd = await run_command(client, "RenameFiles", **{spec.id_param: item_id, "files": file_ids})
        return {"renamed": len(file_ids), "command": cmd}

    @server.tool(name=f"{prefix}_search_all_missing", annotations=WRITE,
                 description=f"Trigger {label} to search indexers for everything monitored that is missing. "
                             "This can queue a lot of indexer requests on a large library.")
    async def search_all_missing() -> dict[str, Any]:
        return await run_command(client, spec.missing_command, monitored=True)

    @server.tool(name=f"{prefix}_search_cutoff_unmet", annotations=WRITE,
                 description=f"Trigger {label} to search for upgrades of everything below its quality cutoff.")
    async def search_cutoff_unmet() -> dict[str, Any]:
        return await run_command(client, spec.cutoff_command, monitored=True)


TagsMode = Literal["add", "remove", "replace"]
