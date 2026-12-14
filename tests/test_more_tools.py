"""Edit, release, history, blocklist, command, config-listing, Radarr collection and SABnzbd job tools,
against a recording fake backend."""

from __future__ import annotations

import json

import httpx
import pytest

from mcp.server.mcpserver.exceptions import ToolError

from media_mcp.config import load_config
from media_mcp.server import build_server

FAKE_KEY = "test-key-not-real"
GB = 1024**3

RELEASES = [
    {"guid": "r-bad", "indexerId": 2, "indexer": "Idx", "title": "Show.S01E01.720p", "approved": False,
     "rejections": ["Not an upgrade"], "quality": {"quality": {"name": "HDTV-720p"}}, "size": GB, "ageHours": 48},
    {"guid": "r-good", "indexerId": 1, "indexer": "Idx", "title": "Show.S01E01.1080p", "approved": True,
     "quality": {"quality": {"name": "WEBDL-1080p"}}, "size": 2 * GB, "ageHours": 12, "protocol": "usenet"},
]
GETS = {
    "/api/v3/release": RELEASES,
    "/api/v1/release": RELEASES,
    "/api/v3/history": {"totalRecords": 1, "records": [
        {"id": 9, "date": "2026-12-01T00:00:00Z", "eventType": "downloadFolderImported",
         "sourceTitle": "Show.S01E01", "quality": {"quality": {"name": "WEBDL-1080p"}},
         "series": {"title": "Example Show"}, "episode": {"seasonNumber": 1, "episodeNumber": 1},
         "data": {"downloadClient": "SABnzbd", "importedPath": "/tv/x.mkv"}}]},
    "/api/v3/history/movie": [
        {"id": 1, "date": "2026-01-01", "eventType": "grabbed", "movie": {"title": "Example Movie"}},
        {"id": 2, "date": "2026-02-01", "eventType": "downloadFolderImported", "movie": {"title": "Example Movie"}}],
    "/api/v3/blocklist": {"totalRecords": 1, "records": [
        {"id": 3, "sourceTitle": "Bad.Release", "quality": {"quality": {"name": "SDTV"}}, "message": "Failed"}]},
    "/api/v3/command": [{"id": 1, "name": "RssSync", "status": "completed", "queued": "2026-12-01"},
                        {"id": 2, "name": "RefreshSeries", "status": "started", "queued": "2026-12-02"}],
    "/api/v3/rename": [{"episodeFileId": 5, "existingPath": "a.mkv", "newPath": "b.mkv"},
                       {"episodeFileId": 6, "existingPath": "c.mkv", "newPath": "d.mkv"}],
    "/api/v1/rename": [],
    "/api/v3/diskspace": [{"path": "/data", "label": "data", "freeSpace": GB, "totalSpace": 4 * GB}],
    "/api/v3/tag": [{"id": 1, "label": "kids"}],
    "/api/v3/indexer": [{"id": 1, "name": "Idx", "protocol": "usenet", "enableRss": True, "fields": []}],
    "/api/v3/downloadclient": [{"id": 1, "name": "SABnzbd", "enable": True, "protocol": "usenet"}],
    "/api/v3/importlist": [{"id": 1, "name": "Trakt", "enabled": True}],
    "/api/v3/qualityprofile": [{"id": 4, "name": "HD-1080p", "cutoff": 7, "upgradeAllowed": True, "items": [
        {"quality": {"id": 3, "name": "WEBDL-720p"}}, {"quality": {"id": 7, "name": "Bluray-1080p"}}]}],
    "/api/v3/wanted/cutoff": {"totalRecords": 1, "records": [
        {"id": 5, "title": "Example Movie", "year": 2020, "hasFile": True, "monitored": True}]},
    "/api/v3/moviefile": [{"id": 8, "relativePath": "Example Movie (2020).mkv", "size": 8 * GB,
                           "quality": {"quality": {"name": "Bluray-1080p"}}, "qualityCutoffNotMet": False,
                           "languages": [{"name": "English"}],
                           "mediaInfo": {"resolution": "1920x1080", "videoCodec": "x265", "audioCodec": "DTS",
                                         "audioChannels": 5.1}}],
    "/api/v3/episodefile": [
        {"id": 5, "seasonNumber": 2, "relativePath": "S02E01.mkv", "size": GB},
        {"id": 4, "seasonNumber": 1, "relativePath": "S01E01.mkv", "size": GB,
         "quality": {"quality": {"name": "HDTV-720p"}}, "qualityCutoffNotMet": True}],
    "/api/v3/collection": [
        {"id": 1, "title": "Example Collection", "monitored": False, "missingMovies": 2,
         "movies": [{"title": "A", "isExisting": True}, {"title": "B"}, {"title": "C"}]},
        {"id": 2, "title": "Other", "movies": []}],
    "/api/v3/collection/1": {"id": 1, "title": "Example Collection", "monitored": False,
                             "movies": [{"title": "A", "year": 2001, "tmdbId": 10, "isExisting": True},
                                        {"title": "B", "year": 2003, "tmdbId": 11, "isExisting": False}]},
}
SAB = {
    "addurl": {"status": True, "nzo_ids": ["SABnzbd_nzo_new"]},
    "get_cats": {"categories": ["*", "tv", "movies"]},
    "switch": {"result": {"priority": 0, "position": 0}},
    "queue": {"status": True, "position": 2},
    "history": {"history": {"noofslots": 1, "slots": [
        {"nzo_id": "SABnzbd_nzo_old", "name": "Old", "status": "Failed", "fail_message": "CRC"}]}},
}


@pytest.fixture
def backend():
    calls: list[tuple[str, str, dict, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path, params = request.url.path, dict(request.url.params)
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, path, params, body))
        if path == "/api":
            assert params.pop("apikey") == FAKE_KEY and params.pop("output") == "json"
            mode = params["mode"]
            if mode == "history" and params.get("name") == "delete":
                return httpx.Response(200, json={"status": True})
            return httpx.Response(200, json=SAB.get(mode, {"status": True}))
        assert request.headers["X-Api-Key"] == FAKE_KEY
        if request.method == "GET" and path in GETS:
            return httpx.Response(200, json=GETS[path])
        if request.method == "POST" and path.endswith("/command"):
            return httpx.Response(201, json={"id": 1, "name": body["name"], "status": "queued"})
        if request.method == "POST" and path.endswith("/release"):
            return httpx.Response(200, json=RELEASES[1])
        if request.method == "PUT" and path.endswith("/editor"):
            ids = next(v for k, v in body.items() if k.endswith("Ids"))
            return httpx.Response(202, json=[{"id": i, "title": f"Item {i}", "artistName": f"Item {i}",
                                              "monitored": body.get("monitored"),
                                              "qualityProfileId": body.get("qualityProfileId")} for i in ids])
        if request.method in ("PUT", "DELETE"):
            return httpx.Response(200)
        return httpx.Response(404, text="not found")

    return calls, handler


def make(handler, **env):
    return build_server(load_config(env=env), transport=httpx.MockTransport(handler))


async def call(server, name, **args):
    result = await server.call_tool(name, args)
    assert not result.is_error, result
    return result.structured_content


def last(calls, method, path_suffix=""):
    return [c for c in calls if c[0] == method and c[1].endswith(path_suffix)][-1]


ALL = {"SONARR_API_KEY": FAKE_KEY, "RADARR_API_KEY": FAKE_KEY, "LIDARR_API_KEY": FAKE_KEY,
       "SABNZBD_API_KEY": FAKE_KEY}
NEW_WRITE = {
    *(f"{p}_{t}" for p in ("sonarr", "radarr", "lidarr") for t in (
        "grab_release", "blocklist_remove", "refresh", "rename_files", "search_all_missing",
        "search_cutoff_unmet")),
    "sonarr_rescan", "radarr_rescan", "sonarr_edit_series", "radarr_edit_movie", "lidarr_edit_artist",
    "radarr_set_collection_monitored", "sabnzbd_add_url", "sabnzbd_pause_jobs", "sabnzbd_resume_jobs",
    "sabnzbd_set_priority", "sabnzbd_move_job", "sabnzbd_set_category", "sabnzbd_set_speed_limit",
    "sabnzbd_retry", "sabnzbd_delete_jobs", "sabnzbd_delete_history",
}
NEW_READ = {
    *(f"{p}_{t}" for p in ("sonarr", "radarr", "lidarr") for t in (
        "history", "blocklist", "commands", "rename_preview", "disk_space", "tags", "indexers",
        "download_clients", "import_lists", "releases")),
    "sonarr_cutoff_unmet", "radarr_cutoff_unmet", "sonarr_episode_files", "radarr_movie_files",
    "radarr_collections", "radarr_collection_movies", "sabnzbd_categories",
}


async def test_read_only_keeps_reads_and_hides_writes(backend):
    _, handler = backend
    ro = {t.name for t in await make(handler, **ALL, MEDIA_MCP_READ_ONLY="true").list_tools()}
    assert NEW_READ <= ro
    assert not NEW_WRITE & ro
    full = {t.name: t for t in await make(handler, **ALL).list_tools()}
    assert NEW_WRITE <= set(full)
    for name in ("sonarr_blocklist_remove", "sabnzbd_delete_jobs", "sabnzbd_delete_history"):
        assert full[name].annotations.destructive_hint is True, name
    assert "lidarr_rescan" not in full  # Lidarr's refresh already rescans


async def test_releases_and_grab(backend):
    calls, handler = backend
    server = make(handler, **ALL)
    out = await call(server, "sonarr_releases", episode_id=11)
    assert last(calls, "GET", "/release")[2] == {"episodeId": "11"}
    assert out["total"] == 2 and out["releases"][0]["guid"] == "r-good"  # approved first
    assert out["releases"][0] == {"guid": "r-good", "indexerId": 1, "indexer": "Idx", "title": "Show.S01E01.1080p",
                                  "protocol": "usenet", "approved": True, "quality": "WEBDL-1080p",
                                  "size_gb": 2.0, "age_days": 0.5}
    assert out["releases"][1]["rejections"] == ["Not an upgrade"]
    await call(server, "sonarr_releases", series_id=7, season_number=1)
    assert last(calls, "GET", "/release")[2] == {"seriesId": "7", "seasonNumber": "1"}
    with pytest.raises(ToolError, match="episode_id"):
        await server.call_tool("sonarr_releases", {"series_id": 7})

    approved = await call(server, "radarr_releases", movie_id=5, approved_only=True)
    assert last(calls, "GET", "/release")[2] == {"movieId": "5"} and approved["total"] == 1
    await call(server, "lidarr_releases", album_id=40)
    assert last(calls, "GET", "/release")[1:3] == ("/api/v1/release", {"albumId": "40"})

    grabbed = await call(server, "radarr_grab_release", guid="r-good", indexer_id=1)
    assert grabbed["grabbed"] is True
    assert last(calls, "POST", "/release")[1:] == ("/api/v3/release", {}, {"guid": "r-good", "indexerId": 1})


async def test_history_blocklist_commands(backend):
    calls, handler = backend
    server = make(handler, SONARR_API_KEY=FAKE_KEY, RADARR_API_KEY=FAKE_KEY)
    hist = await call(server, "sonarr_history", page_size=10)
    assert last(calls, "GET", "/history")[2] == {"pageSize": "10", "sortKey": "date", "sortDirection": "descending",
                                                 "includeSeries": "true", "includeEpisode": "true"}
    assert hist["items"][0] == {"id": 9, "date": "2026-12-01T00:00:00Z", "eventType": "downloadFolderImported",
                                "sourceTitle": "Show.S01E01", "quality": "WEBDL-1080p", "series": "Example Show",
                                "episode": "S01E01", "downloadClient": "SABnzbd", "importedPath": "/tv/x.mkv"}
    movie_hist = await call(server, "radarr_history", item_id=5)
    assert last(calls, "GET", "/history/movie")[2] == {"movieId": "5", "includeMovie": "true"}
    assert [i["id"] for i in movie_hist["items"]] == [2, 1] and movie_hist["items"][0]["movie"] == "Example Movie"

    bl = await call(server, "sonarr_blocklist")
    assert bl["items"][0] == {"id": 3, "sourceTitle": "Bad.Release", "message": "Failed", "quality": "SDTV"}
    await call(server, "sonarr_blocklist_remove", ids=[3])
    assert last(calls, "DELETE")[1:] == ("/api/v3/blocklist/bulk", {}, {"ids": [3]})

    cmds = (await call(server, "sonarr_commands"))["result"]
    assert [c["id"] for c in cmds] == [2, 1]


async def test_commands_and_rename(backend):
    calls, handler = backend
    server = make(handler, **ALL)
    expected = {
        ("sonarr_refresh", 7): {"name": "RefreshSeries", "seriesIds": [7]},
        ("sonarr_refresh", None): {"name": "RefreshSeries"},
        ("sonarr_rescan", 7): {"name": "RescanSeries", "seriesId": 7},
        ("radarr_refresh", 5): {"name": "RefreshMovie", "movieIds": [5]},
        ("radarr_rescan", 5): {"name": "RescanMovie", "movieId": 5},
        ("lidarr_refresh", 3): {"name": "RefreshArtist", "artistIds": [3]},
    }
    for (tool, item), body in expected.items():
        await call(server, tool, **({} if item is None else {"item_id": item}))
        assert last(calls, "POST", "/command")[3] == body, tool
    for prefix, missing, cutoff in (("sonarr", "MissingEpisodeSearch", "CutoffUnmetEpisodeSearch"),
                                    ("radarr", "MissingMoviesSearch", "CutoffUnmetMoviesSearch"),
                                    ("lidarr", "MissingAlbumSearch", "CutoffUnmetAlbumSearch")):
        await call(server, f"{prefix}_search_all_missing")
        assert last(calls, "POST", "/command")[3] == {"name": missing, "monitored": True}
        await call(server, f"{prefix}_search_cutoff_unmet")
        assert last(calls, "POST", "/command")[3] == {"name": cutoff, "monitored": True}

    preview = (await call(server, "sonarr_rename_preview", item_id=7))["result"]
    assert preview[0] == {"episodeFileId": 5, "existingPath": "a.mkv", "newPath": "b.mkv"}
    out = await call(server, "sonarr_rename_files", item_id=7)
    assert out["renamed"] == 2
    assert last(calls, "POST", "/command")[3] == {"name": "RenameFiles", "seriesId": 7, "files": [5, 6]}
    assert (await call(server, "lidarr_rename_files", item_id=3))["renamed"] == 0


async def test_edit_items(backend):
    calls, handler = backend
    server = make(handler, **ALL)
    out = (await call(server, "sonarr_edit_series", series_ids=[7, 8], monitored=False, quality_profile_id=4))["result"]
    assert last(calls, "PUT")[1:] == ("/api/v3/series/editor", {},
                                      {"seriesIds": [7, 8], "monitored": False, "qualityProfileId": 4})
    assert [s["id"] for s in out] == [7, 8] and out[0]["monitored"] is False

    await call(server, "radarr_edit_movie", movie_ids=[5], root_folder_path="/movies2", tag_ids=[1],
               tags_mode="replace", minimum_availability="announced")
    assert last(calls, "PUT")[1:] == ("/api/v3/movie/editor", {}, {
        "movieIds": [5], "rootFolderPath": "/movies2", "minimumAvailability": "announced", "moveFiles": True,
        "tags": [1], "applyTags": "replace"})

    await call(server, "lidarr_edit_artist", artist_ids=[3], metadata_profile_id=2)
    assert last(calls, "PUT")[1:] == ("/api/v1/artist/editor", {}, {"artistIds": [3], "metadataProfileId": 2})

    with pytest.raises(ToolError, match="Nothing to change"):
        await server.call_tool("sonarr_edit_series", {"series_ids": [7]})
    with pytest.raises(ToolError, match="at least one"):
        await server.call_tool("radarr_edit_movie", {"movie_ids": [], "monitored": True})


async def test_config_listings(backend):
    _, handler = backend
    server = make(handler, SONARR_API_KEY=FAKE_KEY)
    assert (await call(server, "sonarr_disk_space"))["result"] == [
        {"path": "/data", "label": "data", "free_gb": 1.0, "total_gb": 4.0}]
    assert (await call(server, "sonarr_tags"))["result"] == [{"id": 1, "label": "kids"}]
    assert (await call(server, "sonarr_indexers"))["result"] == [
        {"id": 1, "name": "Idx", "protocol": "usenet", "enableRss": True}]
    assert (await call(server, "sonarr_download_clients"))["result"][0]["name"] == "SABnzbd"
    assert (await call(server, "sonarr_import_lists"))["result"][0]["name"] == "Trakt"
    assert (await call(server, "sonarr_quality_profiles"))["result"] == [
        {"id": 4, "name": "HD-1080p", "upgradeAllowed": True, "cutoff": "Bluray-1080p"}]


async def test_sonarr_files_and_radarr_extras(backend):
    calls, handler = backend
    server = make(handler, SONARR_API_KEY=FAKE_KEY, RADARR_API_KEY=FAKE_KEY)
    files = (await call(server, "sonarr_episode_files", series_id=7))["result"]
    assert [f["id"] for f in files] == [4, 5] and files[0]["qualityCutoffNotMet"] is True
    assert last(calls, "GET", "/episodefile")[2] == {"seriesId": "7"}
    assert [f["id"] for f in (await call(server, "sonarr_episode_files", series_id=7,
                                         season_number=2))["result"]] == [5]

    mf = (await call(server, "radarr_movie_files", movie_id=5))["result"][0]
    assert mf == {"id": 8, "relativePath": "Example Movie (2020).mkv", "qualityCutoffNotMet": False,
                  "quality": "Bluray-1080p", "size_gb": 8.0, "languages": ["English"], "resolution": "1920x1080",
                  "video_codec": "x265", "audio": "DTS 5.1"}
    cutoff = await call(server, "radarr_cutoff_unmet")
    assert cutoff["total"] == 1 and cutoff["movies"][0]["title"] == "Example Movie"

    cols = (await call(server, "radarr_collections", title_contains="example"))["result"]
    assert cols == [{"id": 1, "title": "Example Collection", "monitored": False, "movies": 3, "not_in_library": 2}]
    detail = await call(server, "radarr_collection_movies", collection_id=1)
    assert detail["not_in_library"] == 1 and detail["items"][1]["isExisting"] is False
    await call(server, "radarr_set_collection_monitored", collection_ids=[1], monitored=True)
    assert last(calls, "PUT")[1:] == ("/api/v3/collection", {},
                                      {"collectionIds": [1], "monitored": True, "searchOnAdd": False})


async def test_sabnzbd_job_tools(backend):
    calls, handler = backend
    server = make(handler, SABNZBD_API_KEY=FAKE_KEY)

    def sab(**expected):
        params = last(calls, "GET")[2]
        assert params == expected, params

    assert (await call(server, "sabnzbd_categories"))["result"] == ["*", "tv", "movies"]
    hist = await call(server, "sabnzbd_history", failed_only=True)
    assert hist["items"][0]["id"] == "SABnzbd_nzo_old"

    out = await call(server, "sabnzbd_add_url", url="https://example.invalid/x.nzb", category="tv", priority="high")
    assert out == {"added": True, "ids": ["SABnzbd_nzo_new"]}
    sab(mode="addurl", name="https://example.invalid/x.nzb", cat="tv", priority="1")

    await call(server, "sabnzbd_pause_jobs", ids=["a", "b"])
    sab(mode="queue", name="pause", value="a,b")
    await call(server, "sabnzbd_resume_jobs", ids=["a"])
    sab(mode="queue", name="resume", value="a")
    assert (await call(server, "sabnzbd_set_priority", id="a", priority="low"))["position"] == 2
    sab(mode="queue", name="priority", value="a", value2="-1")
    await call(server, "sabnzbd_move_job", id="a", position=0)
    sab(mode="switch", value="a", value2="0")
    await call(server, "sabnzbd_set_category", id="a", category="movies")
    sab(mode="change_cat", value="a", value2="movies")
    await call(server, "sabnzbd_set_speed_limit", limit="50%")
    sab(mode="config", name="speedlimit", value="50")
    await call(server, "sabnzbd_set_speed_limit", limit="")
    sab(mode="config", name="speedlimit", value="100")

    await call(server, "sabnzbd_retry", ids=["SABnzbd_nzo_old"])
    sab(mode="retry", value="SABnzbd_nzo_old")
    await call(server, "sabnzbd_retry", all_failed=True)
    sab(mode="retry_all")
    with pytest.raises(ToolError, match="all_failed"):
        await server.call_tool("sabnzbd_retry", {})

    await call(server, "sabnzbd_delete_jobs", ids=["a"])
    sab(mode="queue", name="delete", value="a", del_files="0")
    with pytest.raises(ToolError, match="at least one job"):
        await server.call_tool("sabnzbd_delete_jobs", {"ids": []})

    await call(server, "sabnzbd_delete_history", clear="failed", delete_files=True)
    sab(mode="history", name="delete", value="failed", del_files="1")
    await call(server, "sabnzbd_delete_history", ids=["x", "y"])
    sab(mode="history", name="delete", value="x,y", del_files="0")
    with pytest.raises(ToolError, match="either ids or clear"):
        await server.call_tool("sabnzbd_delete_history", {"ids": ["x"], "clear": "all"})
