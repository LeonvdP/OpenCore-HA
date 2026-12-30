"""The OpenCore library in Home Assistant's media browser, and what a media id plays.

Media ids are `opencore://<kind>/<id>`: kinds `album`, `track`, `artist`, `playlist`, `genre` (a URL-encoded name)
and `radio` (song radio from a track) can be played; `root`, `recent`, `albums`, `artists`, `playlists`,
`favourites`, `genres` and the expandable kinds can be browsed.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote, unquote

from homeassistant.components.media_player import BrowseError, BrowseMedia, MediaClass, MediaType

from .const import SCHEME
from .hub import OpenCoreHub

# (media id, title, class of the children)
TOP = [
    ("recent", "Recently added", MediaClass.ALBUM),
    ("favourites", "Favourite albums", MediaClass.ALBUM),
    ("playlists", "Playlists", MediaClass.PLAYLIST),
    ("artists", "Artists", MediaClass.ARTIST),
    ("albums", "Albums", MediaClass.ALBUM),
    ("genres", "Genres", MediaClass.GENRE),
]

LIMIT = 200

# what a playable kind adds to the queue
PLAY_BODY: dict[str, Callable[[str], dict[str, Any]]] = {
    "album": lambda i: {"album_id": i},
    "track": lambda i: {"track_ids": [i]},
    "playlist": lambda i: {"playlist_id": i},
    "artist": lambda i: {"artist_id": i},
    "genre": lambda i: {"genre": unquote(i)},
    "radio": lambda i: {"radio_track_id": i},
}

# Home Assistant's media types for plain ids
TYPE_KIND = {
    MediaType.ALBUM: "album",
    MediaType.TRACK: "track",
    MediaType.MUSIC: "track",
    MediaType.PLAYLIST: "playlist",
    MediaType.ARTIST: "artist",
    MediaType.GENRE: "genre",
}


def media_id(kind: str, ident: str = "") -> str:
    return f"{SCHEME}{kind}/{ident}" if ident else f"{SCHEME}{kind}"


def parse_media_id(media_type: str | None, media_id_: str) -> tuple[str, str]:
    """(kind, id) of `opencore://kind/id`, or of a plain id with a Home Assistant media type."""
    if media_id_.startswith(SCHEME):
        rest = media_id_[len(SCHEME) :]
        kind, _, ident = rest.partition("/")
        return kind, ident
    kind = TYPE_KIND.get(media_type or "", media_type or "")
    return kind, media_id_


def play_body(media_type: str | None, media_id_: str) -> dict[str, Any]:
    kind, ident = parse_media_id(media_type, media_id_)
    make = PLAY_BODY.get(kind)
    if make is None or not ident:
        raise ValueError(f"OpenCore cannot play {media_id_!r}")
    return make(ident)


def image_id(url: str | None) -> str | None:
    """The image id of an `/api/v1/images/<id>` address."""
    if not url or "/images/" not in url:
        return None
    return url.rsplit("/images/", 1)[1].split("?", 1)[0]


Thumb = Callable[[str, str, str | None], str | None]


def _album(a: dict[str, Any], thumb: Thumb) -> BrowseMedia:
    mid = media_id("album", a["id"])
    title = a.get("title") or "?"
    if a.get("artist_name"):
        title = f"{title} · {a['artist_name']}"
    return BrowseMedia(
        media_class=MediaClass.ALBUM,
        media_content_id=mid,
        media_content_type=MediaType.ALBUM,
        title=title,
        can_play=True,
        can_expand=True,
        thumbnail=thumb(MediaType.ALBUM, mid, image_id(a.get("cover_url"))),
    )


def _track(t: dict[str, Any], thumb: Thumb, cover: str | None = None) -> BrowseMedia:
    mid = media_id("track", t["id"])
    title = t.get("title") or "?"
    if t.get("artist_name"):
        title = f"{title} · {t['artist_name']}"
    return BrowseMedia(
        media_class=MediaClass.TRACK,
        media_content_id=mid,
        media_content_type=MediaType.TRACK,
        title=title,
        can_play=True,
        can_expand=False,
        thumbnail=thumb(MediaType.TRACK, mid, image_id(t.get("cover_url") or cover)),
    )


def _artist(a: dict[str, Any], thumb: Thumb) -> BrowseMedia:
    mid = media_id("artist", a["id"])
    return BrowseMedia(
        media_class=MediaClass.ARTIST,
        media_content_id=mid,
        media_content_type=MediaType.ARTIST,
        title=a.get("name") or "?",
        can_play=True,
        can_expand=True,
        thumbnail=thumb(MediaType.ARTIST, mid, image_id(a.get("image_url"))),
    )


def _playlist(p: dict[str, Any], thumb: Thumb) -> BrowseMedia:
    mid = media_id("playlist", p["id"])
    return BrowseMedia(
        media_class=MediaClass.PLAYLIST,
        media_content_id=mid,
        media_content_type=MediaType.PLAYLIST,
        title=p.get("name") or "?",
        can_play=True,
        can_expand=False,
        thumbnail=thumb(MediaType.PLAYLIST, mid, image_id(p.get("cover_url"))),
    )


def _genre(g: dict[str, Any], thumb: Thumb) -> BrowseMedia:
    mid = media_id("genre", quote(g["name"], safe=""))
    covers = g.get("covers") or []
    return BrowseMedia(
        media_class=MediaClass.GENRE,
        media_content_id=mid,
        media_content_type=MediaType.GENRE,
        title=g["name"],
        can_play=True,
        can_expand=True,
        thumbnail=thumb(MediaType.GENRE, mid, image_id(covers[0] if covers else g.get("image_url"))),
    )


def _folder(kind: str, title: str, child: MediaClass, children: list[BrowseMedia] | None = None, *, can_play: bool = False, thumbnail: str | None = None) -> BrowseMedia:
    return BrowseMedia(
        media_class=MediaClass.DIRECTORY,
        media_content_id=media_id(kind) if "/" not in kind else f"{SCHEME}{kind}",
        media_content_type="opencore",
        title=title,
        can_play=can_play,
        can_expand=True,
        children=children,
        children_media_class=child,
        thumbnail=thumbnail,
    )


def _items(page: Any) -> list[dict[str, Any]]:
    if isinstance(page, dict):
        return page.get("items") or []
    return page or []


async def async_browse(hub: OpenCoreHub, media_content_id: str | None, thumb: Thumb) -> BrowseMedia:
    """The node `media_content_id` (the top level when empty) with its children."""
    kind, ident = parse_media_id(None, media_content_id) if media_content_id else ("root", "")
    api = hub.api
    if kind == "root":
        return _folder("root", hub.server.get("name") or "OpenCore", MediaClass.DIRECTORY, [_folder(k, t, c, None) for k, t, c in TOP])
    if kind == "recent":
        page = await api.request("GET", "/library/albums", params={"sort": "added", "order": "desc", "limit": 60})
        return _folder(kind, "Recently added", MediaClass.ALBUM, [_album(a, thumb) for a in _items(page)])
    if kind == "albums":
        page = await api.request("GET", "/library/albums", params={"sort": "title", "limit": LIMIT})
        return _folder(kind, "Albums", MediaClass.ALBUM, [_album(a, thumb) for a in _items(page)])
    if kind == "favourites":
        page = await api.request("GET", "/me/favourites", params={"type": "album", "limit": LIMIT})
        return _folder(kind, "Favourite albums", MediaClass.ALBUM, [_album(a, thumb) for a in _items(page)])
    if kind == "artists":
        page = await api.request("GET", "/library/artists", params={"sort": "name", "limit": LIMIT})
        return _folder(kind, "Artists", MediaClass.ARTIST, [_artist(a, thumb) for a in _items(page)])
    if kind == "playlists":
        lists = await api.request("GET", "/playlists")
        return _folder(kind, "Playlists", MediaClass.PLAYLIST, [_playlist(p, thumb) for p in _items(lists)])
    if kind == "genres":
        genres = await api.request("GET", "/library/genres")
        return _folder(kind, "Genres", MediaClass.GENRE, [_genre(g, thumb) for g in _items(genres)])
    if kind == "genre" and ident:
        name = unquote(ident)
        page = await api.request("GET", "/library/albums", params={"genre": name, "sort": "title", "limit": LIMIT})
        node = _folder(f"genre/{ident}", name, MediaClass.ALBUM, [_album(a, thumb) for a in _items(page)], can_play=True)
        node.media_content_type = MediaType.GENRE
        return node
    if kind == "artist" and ident:
        artist = await api.request("GET", f"/library/artists/{ident}")
        page = await api.request("GET", "/library/albums", params={"artist_id": ident, "sort": "year", "limit": LIMIT})
        mid = media_id("artist", ident)
        node = _folder(f"artist/{ident}", artist.get("name") or "?", MediaClass.ALBUM, [_album(a, thumb) for a in _items(page)], can_play=True, thumbnail=thumb(MediaType.ARTIST, mid, image_id(artist.get("image_url"))))
        node.media_class = MediaClass.ARTIST
        node.media_content_type = MediaType.ARTIST
        return node
    if kind == "album" and ident:
        album = await api.request("GET", f"/library/albums/{ident}")
        version = album.get("primary_version") or {}
        if not version.get("id"):
            versions = album.get("versions") or []
            version = next((v for v in versions if v.get("is_primary")), versions[0] if versions else {})
        tracks = []
        if version.get("id"):
            detail = await api.request("GET", f"/library/versions/{version['id']}")
            tracks = detail.get("tracks") or []
        mid = media_id("album", ident)
        node = _folder(f"album/{ident}", album.get("title") or "?", MediaClass.TRACK, [_track(t, thumb, album.get("cover_url")) for t in tracks], can_play=True, thumbnail=thumb(MediaType.ALBUM, mid, image_id(album.get("cover_url"))))
        node.media_class = MediaClass.ALBUM
        node.media_content_type = MediaType.ALBUM
        return node
    raise BrowseError(f"OpenCore cannot browse {media_content_id!r}")


async def async_search(hub: OpenCoreHub, query: str, thumb: Thumb) -> list[BrowseMedia]:
    """`/library/search`: artists, albums and tracks."""
    r = await hub.api.request("GET", "/library/search", params={"q": query, "limit": 10}) or {}
    return [
        *(_artist(a, thumb) for a in r.get("artists") or []),
        *(_album(a, thumb) for a in r.get("albums") or []),
        *(_track(t, thumb) for t in r.get("tracks") or []),
    ]
