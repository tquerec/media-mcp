"""Lidarr (music) tools."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from ..client import ArrClient
from ._common import (DESTRUCTIVE, READ, WRITE, ArrSpec, TagsMode, bulk_edit, date_window, gib, pick,
                      register_common, resolve_defaults, run_command, summarize_releases)

API_VERSION = "v1"

SPEC = ArrSpec(
    prefix="lidarr", noun="artist", id_param="artistId", title_key="artistName",
    include={"includeArtist": True, "includeAlbum": True}, history_path="/history/artist",
    refresh=lambda i: ("RefreshArtist", {} if i is None else {"artistIds": [i]}),
    rescan=None,
    missing_command="MissingAlbumSearch", cutoff_command="CutoffUnmetAlbumSearch",
    file_id_key="trackFileId",
)


def _artist(a: dict[str, Any]) -> dict[str, Any]:
    stats = a.get("statistics") or {}
    out = pick(a, "id", "artistName", "foreignArtistId", "status", "monitored", "artistType", "path")
    out.update({k: v for k, v in {
        "albums": stats.get("albumCount"),
        "tracks_on_disk": stats.get("trackFileCount"),
        "tracks_total": stats.get("totalTrackCount"),
        "size_gb": gib(stats.get("sizeOnDisk")),
    }.items() if v is not None})
    if a.get("overview") and "id" not in a:
        out["overview"] = a["overview"][:300]
    return out


def _album(al: dict[str, Any]) -> dict[str, Any]:
    out = pick(al, "id", "title", "releaseDate", "albumType", "monitored")
    if artist := (al.get("artist") or {}).get("artistName"):
        out["artist"] = artist
    stats = al.get("statistics") or {}
    out.update({k: v for k, v in {
        "tracks_on_disk": stats.get("trackFileCount"),
        "tracks_total": stats.get("totalTrackCount"),
        "size_gb": gib(stats.get("sizeOnDisk")),
    }.items() if v is not None})
    return out


def _track(t: dict[str, Any]) -> dict[str, Any]:
    out = pick(t, "id", "mediumNumber", "trackNumber", "title", "hasFile")
    if t.get("duration"):
        out["duration"] = f"{t['duration'] // 60000}:{t['duration'] // 1000 % 60:02d}"
    return out


def register(server: MCPServer, client: ArrClient, read_only: bool) -> None:
    register_common(server, client, SPEC, read_only)

    @server.tool(name="lidarr_lookup_artist", annotations=READ,
                 description="Search for an artist to add (online lookup). Returns foreignArtistId "
                             "(MusicBrainz id) for lidarr_add_artist.")
    async def lookup_artist(term: str, limit: int = 10) -> list[dict[str, Any]]:
        return [_artist(a) for a in (await client.get("/artist/lookup", term=term))[:limit]]

    @server.tool(name="lidarr_list_artists", annotations=READ,
                 description="List artists in the Lidarr library, optionally filtered by name substring.")
    async def list_artists(name_contains: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        items = await client.get("/artist")
        if name_contains:
            items = [a for a in items if name_contains.lower() in (a.get("artistName") or "").lower()]
        return [_artist(a) for a in items[:limit]]

    @server.tool(name="lidarr_calendar", annotations=READ,
                 description="Albums releasing in a date window around today.")
    async def calendar(days_back: int = 7, days_ahead: int = 30) -> list[dict[str, Any]]:
        start, end = date_window(days_back, days_ahead)
        return [_album(a) for a in await client.get("/calendar", start=start, end=end, includeArtist=True)]

    @server.tool(name="lidarr_missing", annotations=READ,
                 description="Monitored albums that are released but not downloaded.")
    async def missing(page_size: int = 50) -> dict[str, Any]:
        data = await client.get("/wanted/missing", pageSize=page_size, includeArtist=True,
                                sortKey="releaseDate", sortDirection="descending")
        return {"total": data.get("totalRecords"), "albums": [_album(a) for a in data.get("records", [])]}

    @server.tool(name="lidarr_metadata_profiles", annotations=READ,
                 description="List Lidarr metadata profiles (ids are used when adding artists).")
    async def metadata_profiles() -> list[dict[str, Any]]:
        return [pick(p, "id", "name") for p in await client.get("/metadataprofile")]

    @server.tool(name="lidarr_list_albums", annotations=READ,
                 description="List a library artist's albums (by Lidarr artist id) with album ids, "
                             "monitored state and tracks on disk.")
    async def list_albums(artist_id: int, monitored_only: bool = False) -> list[dict[str, Any]]:
        albums = await client.get("/album", artistId=artist_id)
        if monitored_only:
            albums = [a for a in albums if a.get("monitored")]
        return [_album(a) for a in sorted(albums or [], key=lambda a: a.get("releaseDate") or "")]

    @server.tool(name="lidarr_list_tracks", annotations=READ,
                 description="List the tracks of an album (by Lidarr album id) and whether each is on disk.")
    async def list_tracks(album_id: int) -> list[dict[str, Any]]:
        tracks = await client.get("/track", albumId=album_id)
        return [_track(t) for t in sorted(tracks or [], key=lambda t: (t.get("mediumNumber") or 0,
                                                                        t.get("absoluteTrackNumber") or 0))]

    @server.tool(name="lidarr_cutoff_unmet", annotations=READ,
                 description="Albums you have whose quality is below the profile's cutoff (upgrade candidates).")
    async def cutoff_unmet(page_size: int = 50) -> dict[str, Any]:
        data = await client.get("/wanted/cutoff", pageSize=page_size, includeArtist=True,
                                sortKey="releaseDate", sortDirection="descending")
        return {"total": data.get("totalRecords"), "albums": [_album(a) for a in data.get("records", [])]}

    @server.tool(name="lidarr_releases", annotations=READ,
                 description="Manual search: ask the indexers for releases of one album (album_id from "
                             "lidarr_list_albums). Shows quality, size, age, seeders and why Lidarr would reject "
                             "each. Grab one with lidarr_grab_release. Can take a minute.")
    async def releases(album_id: int, approved_only: bool = False, limit: int = 25) -> dict[str, Any]:
        return summarize_releases(await client.get("/release", albumId=album_id), limit, approved_only)

    if read_only:
        return

    @server.tool(name="lidarr_edit_artist", annotations=WRITE,
                 description="Change settings of one or more library artists (Lidarr ids): monitored, quality "
                             "or metadata profile, tags, or root folder. Changing the root folder moves the "
                             "files there unless move_files=false. Tag ids from lidarr_tags; "
                             "tags_mode add/remove/replace.")
    async def edit_artist(
        artist_ids: list[int],
        monitored: bool | None = None,
        quality_profile_id: int | None = None,
        metadata_profile_id: int | None = None,
        root_folder_path: str | None = None,
        move_files: bool = True,
        tag_ids: list[int] | None = None,
        tags_mode: TagsMode = "add",
    ) -> list[dict[str, Any]]:
        updated = await bulk_edit(client, SPEC, artist_ids, monitored=monitored,
                                  quality_profile_id=quality_profile_id, root_folder_path=root_folder_path,
                                  move_files=move_files, tag_ids=tag_ids, tags_mode=tags_mode,
                                  metadataProfileId=metadata_profile_id)
        return [{**_artist(a), **pick(a, "qualityProfileId", "metadataProfileId", "tags")} for a in updated]

    @server.tool(name="lidarr_add_artist", annotations=WRITE,
                 description="Add an artist to Lidarr by foreignArtistId (from lidarr_lookup_artist). "
                             "Uses the first quality/metadata profile and root folder unless given.")
    async def add_artist(
        foreign_artist_id: str,
        quality_profile_id: int | None = None,
        metadata_profile_id: int | None = None,
        root_folder_path: str | None = None,
        monitor: Literal["all", "future", "missing", "existing", "latest", "first", "none"] = "all",
        search_now: bool = True,
    ) -> dict[str, Any]:
        found = await client.get("/artist/lookup", term=f"lidarr:{foreign_artist_id}")
        if not found:
            raise ToolError(f"No artist found for id {foreign_artist_id}")
        artist = found[0]
        if artist.get("id"):
            return {"already_in_library": True, **_artist(artist)}
        qp, root = await resolve_defaults(client, quality_profile_id, root_folder_path)
        if metadata_profile_id is None:
            profiles = await client.get("/metadataprofile")
            if not profiles:
                raise ToolError("No metadata profiles configured")
            metadata_profile_id = profiles[0]["id"]
        artist.update({
            "qualityProfileId": qp, "metadataProfileId": metadata_profile_id, "rootFolderPath": root,
            "monitored": monitor != "none",
            "addOptions": {"monitor": monitor, "searchForMissingAlbums": search_now},
        })
        return {"added": True, **_artist(await client.post("/artist", artist))}

    @server.tool(name="lidarr_search_artist", annotations=WRITE,
                 description="Trigger Lidarr to search indexers for missing albums of a library artist (by Lidarr id).")
    async def search_artist(artist_id: int) -> dict[str, Any]:
        return await run_command(client, "ArtistSearch", artistId=artist_id)

    @server.tool(name="lidarr_search_albums", annotations=WRITE,
                 description="Trigger Lidarr to search indexers for specific albums "
                             "(album ids from lidarr_list_albums).")
    async def search_albums(album_ids: list[int]) -> dict[str, Any]:
        if not album_ids:
            raise ToolError("Pass at least one album id")
        return await run_command(client, "AlbumSearch", albumIds=album_ids)

    @server.tool(name="lidarr_set_albums_monitored", annotations=WRITE,
                 description="Turn monitoring on or off for specific albums (ids from lidarr_list_albums). "
                             "Only monitored albums are searched for and downloaded.")
    async def set_albums_monitored(album_ids: list[int], monitored: bool) -> dict[str, Any]:
        if not album_ids:
            raise ToolError("Pass at least one album id")
        await client.put("/album/monitor", {"albumIds": album_ids, "monitored": monitored})
        return {"album_ids": album_ids, "monitored": monitored}

    @server.tool(name="lidarr_delete_artist", annotations=DESTRUCTIVE,
                 description="Remove an artist from Lidarr (by Lidarr id). Files on disk are kept unless "
                             "delete_files=true, which permanently deletes them. "
                             "add_import_exclusion stops import lists from adding it back.")
    async def delete_artist(artist_id: int, delete_files: bool = False,
                            add_import_exclusion: bool = False) -> dict[str, Any]:
        artist = await client.get(f"/artist/{artist_id}")
        await client.delete(f"/artist/{artist_id}", deleteFiles=delete_files,
                            addImportListExclusion=add_import_exclusion)
        return {"deleted": True, "artist": artist.get("artistName"), "files_deleted": delete_files}

    @server.tool(name="lidarr_delete_album", annotations=DESTRUCTIVE,
                 description="Remove one album from Lidarr (by Lidarr album id); the artist stays. Files are "
                             "kept unless delete_files=true. add_import_exclusion stops it being re-added. "
                             "To just stop downloading an album, unmonitor it instead.")
    async def delete_album(album_id: int, delete_files: bool = False,
                           add_import_exclusion: bool = False) -> dict[str, Any]:
        album = await client.get(f"/album/{album_id}")
        await client.delete(f"/album/{album_id}", deleteFiles=delete_files,
                            addImportListExclusion=add_import_exclusion)
        return {"deleted": True, "album": album.get("title"), "files_deleted": delete_files}
