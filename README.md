# OpenCore for Home Assistant

[![Validate](https://github.com/LeonvdP/OpenCore-HA/actions/workflows/validate.yml/badge.svg)](https://github.com/LeonvdP/OpenCore-HA/actions/workflows/validate.yml)

Home Assistant integration for OpenCore, a self-hosted music server ([apps for Android and
Windows](https://github.com/LeonvdP/OpenCore-Clients)).
Every OpenCore zone becomes a media player, with the media card, the media browser (library, playlists, favourites,
genres and search), `media_player.play_media` and voice control. Changes arrive at once: the integration listens to the
server instead of polling it.

You need a running OpenCore server and an OpenCore account.

## Install

### With HACS

[![Open this repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=LeonvdP&repository=OpenCore-HA&category=integration)

Use the button, or add it by hand:

1. In HACS, open the menu at the top right and choose **Custom repositories**.
2. Enter `https://github.com/LeonvdP/OpenCore-HA`, choose the type **Integration** and add it.
3. Download **OpenCore** and restart Home Assistant.

HACS tells you when a new version is out.

### By hand

Copy `custom_components/opencore` from the [latest release](https://github.com/LeonvdP/OpenCore-HA/releases/latest) to
`/config/custom_components/opencore` and restart Home Assistant.

## Set up

1. Go to **Settings → Devices & services**. OpenCore is usually discovered. If it isn't, choose
   **Add integration → OpenCore** and enter the server's address on your network, for example `http://192.168.1.20:8443`.
2. Sign in with an OpenCore account. If the account uses two-factor sign-in, you are asked for a code.

Home Assistant becomes one of the account's devices, named "Home Assistant". Your password is not stored, only a token.
Every zone the account may use becomes a media player.

If you revoke the "Home Assistant" device in OpenCore (Settings → Devices), Home Assistant asks you to sign in again.
Removing the integration signs it out.

## Play from automations and scripts

`media_player.play_media` accepts these ids:

| `media_content_id` | Plays |
|---|---|
| `opencore://album/<id>` | an album (its primary version) |
| `opencore://track/<id>` | a track |
| `opencore://playlist/<id>` | a playlist |
| `opencore://artist/<id>` | an artist's albums in release order |
| `opencore://genre/<name>` | albums of a genre, shuffled (name URL-encoded) |
| `opencore://radio/<track id>` | song radio from a track |

A plain id with `media_content_type` `album`, `track`, `playlist`, `artist` or `genre` works too. The media browser shows
the ids of everything in it. With `enqueue` you choose what happens to the queue: `play` and `replace` play now, `next`
plays next, and `add` adds to the end.

```yaml
actions:
  - action: media_player.play_media
    target:
      entity_id: media_player.living_room
    data:
      media_content_id: opencore://album/f226159b-d894-4b09-8f47-d17d79584296
      media_content_type: album
```

The media players also support play, pause, stop, next, previous, seek, volume (for zones with a hardware volume),
shuffle, repeat and clearing the playlist. Extra attributes are `quality`, `radio`, `queue_length`, `queue_position`,
`route` and `zone_id`.

## Versions

The integration has the same version number as OpenCore and gets a release with every OpenCore release. Use the version
that matches your server. It requires Home Assistant 2026.11 or later.

## License

[AGPL-3.0](LICENSE)
