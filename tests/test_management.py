"""Delete, queue-removal, Sonarr season/episode and Lidarr album tools, against a recording fake backend."""

from __future__ import annotations

import json

import httpx
import pytest

from mcp.server.mcpserver.exceptions import ToolError

from media_mcp.config import load_config
from media_mcp.server import build_server

FAKE_KEY = "test-key-not-real"

SERIES = {"id": 7, "title": "Example Show", "seasons": [
    {"seasonNumber": 1, "monitored": True,
     "statistics": {"episodeFileCount": 2, "episodeCount": 2, "totalEpisodeCount": 2, "sizeOnDisk": 3 * 1024**3}},
    {"seasonNumber": 2, "monitored": True, "statistics": {"episodeFileCount": 0, "totalEpisodeCount": 8}},
]}
GETS = {
    "/api/v3/series/7": SERIES,
    "/api/v3/episode": [
        {"id": 12, "seasonNumber": 1, "episodeNumber": 2, "title": "Two", "hasFile": False, "monitored": True},
        {"id": 11, "seasonNumber": 1, "episodeNumber": 1, "title": "One", "hasFile": True, "monitored": True,
         "episodeFile": {"size": 1024**3, "relativePath": "S01E01.mkv",
                         "quality": {"quality": {"name": "WEBDL-1080p"}}}},
    ],
    "/api/v3/movie/5": {"id": 5, "title": "Example Movie"},
    "/api/v1/artist/3": {"id": 3, "artistName": "Example Band"},
    "/api/v1/album/40": {"id": 40, "title": "Second"},
    "/api/v1/album": [
        {"id": 40, "title": "Second", "releaseDate": "2022-01-01", "monitored": False},
        {"id": 39, "title": "First", "releaseDate": "2020-01-01", "monitored": True,
         "statistics": {"trackFileCount": 9, "totalTrackCount": 10, "sizeOnDisk": 1024**3}},
    ],
    "/api/v1/track": [
        {"id": 2, "mediumNumber": 1, "absoluteTrackNumber": 2, "trackNumber": "2", "title": "B",
         "hasFile": False, "duration": 61000},
        {"id": 1, "mediumNumber": 1, "absoluteTrackNumber": 1, "trackNumber": "1", "title": "A",
         "hasFile": True, "duration": 185000},
    ],
    "/api/v1/wanted/cutoff": {"totalRecords": 1, "records": [
        {"id": 39, "title": "First", "monitored": True, "artist": {"artistName": "Example Band"}}]},
}


@pytest.fixture
def backend():
    calls: list[tuple[str, str, dict, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Api-Key"] == FAKE_KEY
        path, params = request.url.path, dict(request.url.params)
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, path, params, body))
        if request.method == "GET" and path in GETS:
            return httpx.Response(200, json=GETS[path])
        if request.method == "POST" and path.endswith("/command"):
            return httpx.Response(201, json={"id": 1, "name": body["name"], "status": "queued"})
        if request.method in ("PUT", "DELETE"):
            return httpx.Response(200, json=body or {}) if request.method == "PUT" else httpx.Response(200)
        return httpx.Response(404, text="not found")

    return calls, handler


def make(handler, **env):
    return build_server(load_config(env=env), transport=httpx.MockTransport(handler))


async def call(server, name, **args):
    result = await server.call_tool(name, args)
    assert not result.is_error, result
    return result.structured_content


def last(calls, method):
    return [c for c in calls if c[0] == method][-1]


ALL = {"SONARR_API_KEY": FAKE_KEY, "RADARR_API_KEY": FAKE_KEY, "LIDARR_API_KEY": FAKE_KEY}


async def test_read_only_hides_new_write_and_destructive_tools(backend):
    _, handler = backend
    tools = {t.name: t for t in await make(handler, **ALL, MEDIA_MCP_READ_ONLY="true").list_tools()}
    assert {"sonarr_list_episodes", "sonarr_list_seasons", "lidarr_list_albums",
            "lidarr_list_tracks", "lidarr_cutoff_unmet"} <= set(tools)
    hidden = {"sonarr_delete_series", "radarr_delete_movie", "lidarr_delete_artist", "lidarr_delete_album",
              "sonarr_queue_remove", "radarr_queue_remove", "lidarr_queue_remove", "sonarr_search_season",
              "sonarr_search_episodes", "sonarr_set_season_monitored", "sonarr_set_episodes_monitored",
              "lidarr_search_albums", "lidarr_set_albums_monitored"}
    assert not hidden & set(tools)


async def test_destructive_tools_are_annotated(backend):
    _, handler = backend
    tools = {t.name: t for t in await make(handler, **ALL).list_tools()}
    for name in ("sonarr_delete_series", "radarr_delete_movie", "lidarr_delete_artist",
                 "lidarr_delete_album", "radarr_queue_remove"):
        assert tools[name].annotations.destructive_hint is True, name
    assert tools["sonarr_search_season"].annotations.destructive_hint is False


async def test_delete_keeps_files_by_default(backend):
    calls, handler = backend
    server = make(handler, **ALL)
    out = await call(server, "sonarr_delete_series", series_id=7)
    assert out == {"deleted": True, "title": "Example Show", "files_deleted": False}
    assert last(calls, "DELETE")[1:3] == ("/api/v3/series/7",
                                          {"deleteFiles": "false", "addImportListExclusion": "false"})
    await call(server, "radarr_delete_movie", movie_id=5, delete_files=True, add_import_exclusion=True)
    assert last(calls, "DELETE")[1:3] == ("/api/v3/movie/5",
                                          {"deleteFiles": "true", "addImportExclusion": "true"})
    await call(server, "lidarr_delete_artist", artist_id=3)
    assert last(calls, "DELETE")[1] == "/api/v1/artist/3"
    out = await call(server, "lidarr_delete_album", album_id=40, delete_files=True)
    assert out["album"] == "Second" and last(calls, "DELETE")[2]["deleteFiles"] == "true"


async def test_queue_remove(backend):
    calls, handler = backend
    server = make(handler, **ALL)
    out = await call(server, "radarr_queue_remove", ids=[4, 5], blocklist=True)
    assert out["blocklisted"] is True
    method, path, params, body = last(calls, "DELETE")
    assert path == "/api/v3/queue/bulk" and body == {"ids": [4, 5]}
    assert params == {"removeFromClient": "true", "blocklist": "true", "skipRedownload": "false"}
    await call(server, "lidarr_queue_remove", ids=[1], remove_from_client=False)
    assert last(calls, "DELETE")[1:3] == ("/api/v1/queue/bulk", {"removeFromClient": "false",
                                                                 "blocklist": "false", "skipRedownload": "false"})
    with pytest.raises(ToolError, match="at least one"):
        await server.call_tool("sonarr_queue_remove", {"ids": []})


async def test_sonarr_seasons_and_episodes(backend):
    calls, handler = backend
    server = make(handler, SONARR_API_KEY=FAKE_KEY)
    seasons = (await call(server, "sonarr_list_seasons", series_id=7))["result"]
    assert seasons[0] == {"season": 1, "monitored": True, "episodes_on_disk": 2, "episodes_aired": 2,
                          "episodes_total": 2, "size_gb": 3.0}
    eps = (await call(server, "sonarr_list_episodes", series_id=7, season_number=1))["result"]
    assert [e["id"] for e in eps] == [11, 12]
    assert eps[0]["file"] == {"quality": "WEBDL-1080p", "size_gb": 1.0, "path": "S01E01.mkv"}
    assert last(calls, "GET")[2] == {"seriesId": "7", "seasonNumber": "1", "includeEpisodeFile": "true"}

    await call(server, "sonarr_search_season", series_id=7, season_number=2)
    assert last(calls, "POST")[3] == {"name": "SeasonSearch", "seriesId": 7, "seasonNumber": 2}
    await call(server, "sonarr_search_episodes", episode_ids=[11, 12])
    assert last(calls, "POST")[3] == {"name": "EpisodeSearch", "episodeIds": [11, 12]}

    await call(server, "sonarr_set_season_monitored", series_id=7, season_number=2, monitored=False)
    _, path, _, body = last(calls, "PUT")
    assert path == "/api/v3/series/7"
    assert [s["monitored"] for s in body["seasons"]] == [True, False]
    with pytest.raises(ToolError, match="no season 9"):
        await server.call_tool("sonarr_set_season_monitored",
                               {"series_id": 7, "season_number": 9, "monitored": True})

    await call(server, "sonarr_set_episodes_monitored", episode_ids=[12], monitored=False)
    assert last(calls, "PUT")[1:] == ("/api/v3/episode/monitor", {},
                                      {"episodeIds": [12], "monitored": False})


async def test_lidarr_albums_and_tracks(backend):
    calls, handler = backend
    server = make(handler, LIDARR_API_KEY=FAKE_KEY)
    albums = (await call(server, "lidarr_list_albums", artist_id=3))["result"]
    assert [a["id"] for a in albums] == [39, 40]
    assert albums[0]["tracks_on_disk"] == 9 and albums[0]["size_gb"] == 1.0
    assert [a["id"] for a in (await call(server, "lidarr_list_albums", artist_id=3,
                                         monitored_only=True))["result"]] == [39]

    tracks = (await call(server, "lidarr_list_tracks", album_id=39))["result"]
    assert [t["title"] for t in tracks] == ["A", "B"] and tracks[0]["duration"] == "3:05"

    cutoff = await call(server, "lidarr_cutoff_unmet")
    assert cutoff["total"] == 1 and cutoff["albums"][0]["artist"] == "Example Band"

    await call(server, "lidarr_search_albums", album_ids=[40])
    assert last(calls, "POST")[3] == {"name": "AlbumSearch", "albumIds": [40]}
    await call(server, "lidarr_set_albums_monitored", album_ids=[40], monitored=True)
    assert last(calls, "PUT")[1:] == ("/api/v1/album/monitor", {}, {"albumIds": [40], "monitored": True})
