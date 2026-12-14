"""Radarr (movies) tools."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from ..client import ArrClient
from ._common import (DESTRUCTIVE, READ, WRITE, ArrSpec, TagsMode, bulk_edit, date_window, gib, media_file,
                      pick, register_common, resolve_defaults, run_command, summarize_releases)

API_VERSION = "v3"

SPEC = ArrSpec(
    prefix="radarr", noun="movie", id_param="movieId", title_key="title",
    include={"includeMovie": True}, history_path="/history/movie",
    refresh=lambda i: ("RefreshMovie", {} if i is None else {"movieIds": [i]}),
    rescan=lambda i: ("RescanMovie", {} if i is None else {"movieId": i}),
    missing_command="MissingMoviesSearch", cutoff_command="CutoffUnmetMoviesSearch",
    file_id_key="movieFileId",
)


def _movie(m: dict[str, Any]) -> dict[str, Any]:
    out = pick(m, "id", "title", "year", "tmdbId", "imdbId", "status", "monitored", "hasFile",
               "minimumAvailability", "path")
    if m.get("sizeOnDisk"):
        out["size_gb"] = gib(m["sizeOnDisk"])
    if m.get("overview") and "id" not in m:
        out["overview"] = m["overview"][:300]
    return out


def _collection(c: dict[str, Any]) -> dict[str, Any]:
    movies = c.get("movies") or []
    out = pick(c, "id", "title", "tmdbId", "monitored", "qualityProfileId", "rootFolderPath")
    out["movies"] = len(movies)
    missing = c.get("missingMovies")
    out["not_in_library"] = missing if missing is not None else sum(1 for m in movies if not m.get("isExisting"))
    return out


def register(server: MCPServer, client: ArrClient, read_only: bool) -> None:
    register_common(server, client, SPEC, read_only)

    @server.tool(name="radarr_lookup_movie", annotations=READ,
                 description="Search for a movie to add (online lookup). Returns tmdbId for radarr_add_movie.")
    async def lookup_movie(term: str, limit: int = 10) -> list[dict[str, Any]]:
        return [_movie(m) for m in (await client.get("/movie/lookup", term=term))[:limit]]

    @server.tool(name="radarr_list_movies", annotations=READ,
                 description="List movies in the Radarr library, optionally filtered by title substring or missing files.")
    async def list_movies(title_contains: str | None = None, missing_only: bool = False,
                          limit: int = 100) -> list[dict[str, Any]]:
        items = await client.get("/movie")
        if title_contains:
            items = [m for m in items if title_contains.lower() in (m.get("title") or "").lower()]
        if missing_only:
            items = [m for m in items if m.get("monitored") and not m.get("hasFile")]
        return [_movie(m) for m in items[:limit]]

    @server.tool(name="radarr_calendar", annotations=READ,
                 description="Movies with cinema, digital or physical releases in a date window around today.")
    async def calendar(days_back: int = 7, days_ahead: int = 30) -> list[dict[str, Any]]:
        start, end = date_window(days_back, days_ahead)
        movies = await client.get("/calendar", start=start, end=end)
        return [pick(m, "title", "year", "inCinemas", "digitalRelease", "physicalRelease", "hasFile", "monitored")
                for m in movies]

    @server.tool(name="radarr_cutoff_unmet", annotations=READ,
                 description="Movies you have whose quality is below the profile's cutoff (upgrade candidates).")
    async def cutoff_unmet(page_size: int = 50) -> dict[str, Any]:
        data = await client.get("/wanted/cutoff", pageSize=page_size)
        return {"total": data.get("totalRecords"), "movies": [_movie(m) for m in data.get("records", [])]}

    @server.tool(name="radarr_movie_files", annotations=READ,
                 description="Details of a library movie's file(s) on disk (by Radarr id): path, size, quality, "
                             "languages, codecs, resolution and whether it is below the cutoff.")
    async def movie_files(movie_id: int) -> list[dict[str, Any]]:
        return [media_file(f) for f in await client.get("/moviefile", movieId=movie_id) or []]

    @server.tool(name="radarr_releases", annotations=READ,
                 description="Manual search: ask the indexers for releases of a library movie (by Radarr id). "
                             "Shows quality, size, age, seeders and why Radarr would reject each. Grab one with "
                             "radarr_grab_release. Can take a minute.")
    async def releases(movie_id: int, approved_only: bool = False, limit: int = 25) -> dict[str, Any]:
        return summarize_releases(await client.get("/release", movieId=movie_id), limit, approved_only)

    @server.tool(name="radarr_collections", annotations=READ,
                 description="Movie collections (e.g. a film series) Radarr knows about, whether each is "
                             "monitored, and how many of its movies are not in the library.")
    async def collections(title_contains: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        items = await client.get("/collection") or []
        if title_contains:
            items = [c for c in items if title_contains.lower() in (c.get("title") or "").lower()]
        return [_collection(c) for c in items[:limit]]

    @server.tool(name="radarr_collection_movies", annotations=READ,
                 description="The movies in one collection (by collection id from radarr_collections) and "
                             "which are already in the library.")
    async def collection_movies(collection_id: int) -> dict[str, Any]:
        c = await client.get(f"/collection/{collection_id}")
        return {**_collection(c), "items": [pick(m, "title", "year", "tmdbId", "isExisting", "isExcluded")
                                            for m in c.get("movies") or []]}

    if read_only:
        return

    @server.tool(name="radarr_edit_movie", annotations=WRITE,
                 description="Change settings of one or more library movies (Radarr ids): monitored, quality "
                             "profile, minimum availability, tags, or root folder. Changing the root folder "
                             "moves the files there unless move_files=false. Tag ids from radarr_tags; "
                             "tags_mode add/remove/replace.")
    async def edit_movie(
        movie_ids: list[int],
        monitored: bool | None = None,
        quality_profile_id: int | None = None,
        root_folder_path: str | None = None,
        move_files: bool = True,
        minimum_availability: Literal["announced", "inCinemas", "released"] | None = None,
        tag_ids: list[int] | None = None,
        tags_mode: TagsMode = "add",
    ) -> list[dict[str, Any]]:
        updated = await bulk_edit(client, SPEC, movie_ids, monitored=monitored,
                                  quality_profile_id=quality_profile_id, root_folder_path=root_folder_path,
                                  move_files=move_files, tag_ids=tag_ids, tags_mode=tags_mode,
                                  minimumAvailability=minimum_availability)
        return [{**_movie(m), **pick(m, "qualityProfileId", "tags")} for m in updated]

    @server.tool(name="radarr_set_collection_monitored", annotations=WRITE,
                 description="Monitor or unmonitor a collection (ids from radarr_collections). A monitored "
                             "collection adds its missing movies to Radarr; search_on_add also searches for them.")
    async def set_collection_monitored(collection_ids: list[int], monitored: bool,
                                       search_on_add: bool = False) -> dict[str, Any]:
        if not collection_ids:
            raise ToolError("Pass at least one collection id")
        await client.put("/collection", {"collectionIds": collection_ids, "monitored": monitored,
                                         "searchOnAdd": search_on_add})
        return {"collection_ids": collection_ids, "monitored": monitored}

    @server.tool(name="radarr_add_movie", annotations=WRITE,
                 description="Add a movie to Radarr by tmdbId (from radarr_lookup_movie). "
                             "Uses the first quality profile/root folder unless given.")
    async def add_movie(
        tmdb_id: int,
        quality_profile_id: int | None = None,
        root_folder_path: str | None = None,
        minimum_availability: Literal["announced", "inCinemas", "released"] = "released",
        search_now: bool = True,
    ) -> dict[str, Any]:
        movie = await client.get("/movie/lookup/tmdb", tmdbId=tmdb_id)
        if not movie:
            raise ToolError(f"No movie found for tmdbId {tmdb_id}")
        if movie.get("id"):
            return {"already_in_library": True, **_movie(movie)}
        qp, root = await resolve_defaults(client, quality_profile_id, root_folder_path)
        movie.update({
            "qualityProfileId": qp, "rootFolderPath": root, "monitored": True,
            "minimumAvailability": minimum_availability,
            "addOptions": {"searchForMovie": search_now},
        })
        return {"added": True, **_movie(await client.post("/movie", movie))}

    @server.tool(name="radarr_search_movie", annotations=WRITE,
                 description="Trigger Radarr to search indexers for a library movie (by Radarr id).")
    async def search_movie(movie_id: int) -> dict[str, Any]:
        return await run_command(client, "MoviesSearch", movieIds=[movie_id])

    @server.tool(name="radarr_delete_movie", annotations=DESTRUCTIVE,
                 description="Remove a movie from Radarr (by Radarr id). Files on disk are kept unless "
                             "delete_files=true, which permanently deletes them. "
                             "add_import_exclusion stops import lists from adding it back.")
    async def delete_movie(movie_id: int, delete_files: bool = False,
                           add_import_exclusion: bool = False) -> dict[str, Any]:
        movie = await client.get(f"/movie/{movie_id}")
        await client.delete(f"/movie/{movie_id}", deleteFiles=delete_files,
                            addImportExclusion=add_import_exclusion)
        return {"deleted": True, "title": movie.get("title"), "files_deleted": delete_files}
