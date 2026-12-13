"""Sonarr (TV) tools."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from ..client import ArrClient
from ._common import (DESTRUCTIVE, READ, WRITE, date_window, gib, pick, register_common, resolve_defaults,
                      run_command)

API_VERSION = "v3"


def _series(s: dict[str, Any]) -> dict[str, Any]:
    stats = s.get("statistics") or {}
    out = pick(s, "id", "title", "year", "tvdbId", "status", "network", "monitored", "path")
    out.update({k: v for k, v in {
        "seasons": stats.get("seasonCount", len(s.get("seasons") or []) or None),
        "episodes_on_disk": stats.get("episodeFileCount"),
        "episodes_total": stats.get("totalEpisodeCount"),
        "size_gb": gib(stats.get("sizeOnDisk")),
    }.items() if v is not None})
    if s.get("overview") and "id" not in s:  # lookup results: include a short overview
        out["overview"] = s["overview"][:300]
    return out


def _episode(e: dict[str, Any]) -> dict[str, Any]:
    out = pick(e, "id", "seasonNumber", "episodeNumber", "title", "airDateUtc", "hasFile", "monitored")
    if f := e.get("episodeFile"):
        out["file"] = {k: v for k, v in {
            "quality": ((f.get("quality") or {}).get("quality") or {}).get("name"),
            "size_gb": gib(f.get("size")),
            "path": f.get("relativePath") or f.get("path"),
        }.items() if v is not None}
    return out


def register(server: MCPServer, client: ArrClient, read_only: bool) -> None:
    register_common(server, client, "sonarr", {"includeSeries": True, "includeEpisode": True}, read_only)

    @server.tool(name="sonarr_lookup_series", annotations=READ,
                 description="Search for a TV series to add (online lookup). Returns tvdbId for sonarr_add_series.")
    async def lookup_series(term: str, limit: int = 10) -> list[dict[str, Any]]:
        return [_series(s) for s in (await client.get("/series/lookup", term=term))[:limit]]

    @server.tool(name="sonarr_list_series", annotations=READ,
                 description="List series in the Sonarr library, optionally filtered by a title substring.")
    async def list_series(title_contains: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        items = await client.get("/series")
        if title_contains:
            items = [s for s in items if title_contains.lower() in (s.get("title") or "").lower()]
        return [_series(s) for s in items[:limit]]

    @server.tool(name="sonarr_calendar", annotations=READ,
                 description="Episodes airing in a date window around today.")
    async def calendar(days_back: int = 1, days_ahead: int = 7) -> list[dict[str, Any]]:
        start, end = date_window(days_back, days_ahead)
        eps = await client.get("/calendar", start=start, end=end, includeSeries=True)
        return [{
            "series": (e.get("series") or {}).get("title"),
            "season": e.get("seasonNumber"), "episode": e.get("episodeNumber"),
            "title": e.get("title"), "air_date_utc": e.get("airDateUtc"),
            "has_file": e.get("hasFile"), "monitored": e.get("monitored"),
        } for e in eps]

    @server.tool(name="sonarr_missing", annotations=READ,
                 description="Monitored episodes that have aired but are not downloaded.")
    async def missing(page_size: int = 50) -> dict[str, Any]:
        data = await client.get("/wanted/missing", pageSize=page_size, includeSeries=True,
                                sortKey="airDateUtc", sortDirection="descending")
        return {"total": data.get("totalRecords"), "episodes": [{
            "series": (e.get("series") or {}).get("title"),
            "season": e.get("seasonNumber"), "episode": e.get("episodeNumber"),
            "title": e.get("title"), "air_date_utc": e.get("airDateUtc"),
        } for e in data.get("records", [])]}

    @server.tool(name="sonarr_list_episodes", annotations=READ,
                 description="List a library series' episodes (by Sonarr series id), optionally one season. "
                             "Shows episode ids, monitored state and file quality/size.")
    async def list_episodes(series_id: int, season_number: int | None = None) -> list[dict[str, Any]]:
        eps = await client.get("/episode", seriesId=series_id, seasonNumber=season_number,
                               includeEpisodeFile=True)
        return [_episode(e) for e in sorted(eps or [], key=lambda e: (e.get("seasonNumber", 0),
                                                                       e.get("episodeNumber", 0)))]

    @server.tool(name="sonarr_list_seasons", annotations=READ,
                 description="List a library series' seasons (by Sonarr series id) with monitored state "
                             "and how many episodes are on disk.")
    async def list_seasons(series_id: int) -> list[dict[str, Any]]:
        series = await client.get(f"/series/{series_id}")
        out = []
        for season in series.get("seasons") or []:
            stats = season.get("statistics") or {}
            out.append({k: v for k, v in {
                "season": season.get("seasonNumber"), "monitored": season.get("monitored"),
                "episodes_on_disk": stats.get("episodeFileCount"),
                "episodes_aired": stats.get("episodeCount"),
                "episodes_total": stats.get("totalEpisodeCount"),
                "size_gb": gib(stats.get("sizeOnDisk")),
            }.items() if v is not None})
        return out

    if read_only:
        return

    @server.tool(name="sonarr_add_series", annotations=WRITE,
                 description="Add a series to Sonarr by tvdbId (from sonarr_lookup_series). "
                             "Uses the first quality profile/root folder unless given.")
    async def add_series(
        tvdb_id: int,
        quality_profile_id: int | None = None,
        root_folder_path: str | None = None,
        monitor: Literal["all", "future", "missing", "existing", "firstSeason", "lastSeason", "pilot", "none"] = "all",
        search_now: bool = True,
    ) -> dict[str, Any]:
        found = await client.get("/series/lookup", term=f"tvdb:{tvdb_id}")
        if not found:
            raise ToolError(f"No series found for tvdbId {tvdb_id}")
        series = found[0]
        if series.get("id"):
            return {"already_in_library": True, **_series(series)}
        qp, root = await resolve_defaults(client, quality_profile_id, root_folder_path)
        series.update({
            "qualityProfileId": qp, "rootFolderPath": root, "monitored": monitor != "none",
            "seasonFolder": True,
            "addOptions": {"monitor": monitor, "searchForMissingEpisodes": search_now},
        })
        return {"added": True, **_series(await client.post("/series", series))}

    @server.tool(name="sonarr_search_series", annotations=WRITE,
                 description="Trigger Sonarr to search indexers for missing episodes of a library series (by Sonarr id).")
    async def search_series(series_id: int) -> dict[str, Any]:
        return await run_command(client, "SeriesSearch", seriesId=series_id)

    @server.tool(name="sonarr_search_season", annotations=WRITE,
                 description="Trigger Sonarr to search indexers for one season of a library series "
                             "(season packs are preferred).")
    async def search_season(series_id: int, season_number: int) -> dict[str, Any]:
        return await run_command(client, "SeasonSearch", seriesId=series_id, seasonNumber=season_number)

    @server.tool(name="sonarr_search_episodes", annotations=WRITE,
                 description="Trigger Sonarr to search indexers for specific episodes "
                             "(episode ids from sonarr_list_episodes).")
    async def search_episodes(episode_ids: list[int]) -> dict[str, Any]:
        if not episode_ids:
            raise ToolError("Pass at least one episode id")
        return await run_command(client, "EpisodeSearch", episodeIds=episode_ids)

    @server.tool(name="sonarr_set_season_monitored", annotations=WRITE,
                 description="Turn monitoring on or off for one season of a library series. "
                             "Sonarr applies the change to that season's episodes too.")
    async def set_season_monitored(series_id: int, season_number: int, monitored: bool) -> dict[str, Any]:
        series = await client.get(f"/series/{series_id}")
        seasons = series.get("seasons") or []
        match = [s for s in seasons if s.get("seasonNumber") == season_number]
        if not match:
            raise ToolError(f"Series {series_id} has no season {season_number}")
        match[0]["monitored"] = monitored
        await client.put(f"/series/{series_id}", series)
        return {"series": series.get("title"), "season": season_number, "monitored": monitored}

    @server.tool(name="sonarr_set_episodes_monitored", annotations=WRITE,
                 description="Turn monitoring on or off for specific episodes (ids from sonarr_list_episodes).")
    async def set_episodes_monitored(episode_ids: list[int], monitored: bool) -> dict[str, Any]:
        if not episode_ids:
            raise ToolError("Pass at least one episode id")
        await client.put("/episode/monitor", {"episodeIds": episode_ids, "monitored": monitored})
        return {"episode_ids": episode_ids, "monitored": monitored}

    @server.tool(name="sonarr_delete_series", annotations=DESTRUCTIVE,
                 description="Remove a series from Sonarr (by Sonarr id). Files on disk are kept unless "
                             "delete_files=true, which permanently deletes them. "
                             "add_import_exclusion stops import lists from adding it back.")
    async def delete_series(series_id: int, delete_files: bool = False,
                            add_import_exclusion: bool = False) -> dict[str, Any]:
        series = await client.get(f"/series/{series_id}")
        await client.delete(f"/series/{series_id}", deleteFiles=delete_files,
                            addImportListExclusion=add_import_exclusion)
        return {"deleted": True, "title": series.get("title"), "files_deleted": delete_files}
