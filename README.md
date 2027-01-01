<div align="center">

<img src="https://github.com/phoenixthrush/AniWorld-Downloader/blob/models/.github/assets/aniworld-banner.png?raw=true" alt="AniWorld Downloader" width="100%" />

# AniWorld Downloader

**Find, download, and watch anime, movies, and series, or save manga to read later.**<br />
One app with a Web UI, a terminal menu, and a CLI for Windows, macOS, Linux, and Docker. Free and open source.

[![Release](https://img.shields.io/github/v/release/phoenixthrush/AniWorld-Downloader?style=flat-square&label=release&color=7357d9)](https://github.com/phoenixthrush/AniWorld-Downloader/releases/latest)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Fphoenixthrush%2FAniWorld-Downloader%2Fmodels%2Fpyproject.toml&style=flat-square&label=python&color=7357d9)](https://pypi.org/project/aniworld/)
[![License](https://img.shields.io/github/license/phoenixthrush/AniWorld-Downloader?style=flat-square&color=7357d9)](https://github.com/phoenixthrush/AniWorld-Downloader/blob/models/LICENSE)
[![Stars](https://img.shields.io/github/stars/phoenixthrush/AniWorld-Downloader?style=flat-square&color=7357d9)](https://github.com/phoenixthrush/AniWorld-Downloader)
[![Discord](https://img.shields.io/badge/discord-join-5865F2?style=flat-square&logo=discord&logoColor=white)](https://discord.gg/BfDvrKd8V5)

[**Documentation**](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/) · [Quick start](#quick-start) · [Supported sites](#supported-sites) · [Discord](https://discord.gg/BfDvrKd8V5) · [Sponsor](https://github.com/sponsors/phoenixthrush)

<br />

<img src="https://github.com/phoenixthrush/AniWorld-Downloader/blob/models/.github/assets/webui-home.webp?raw=true" alt="Web UI home page with site tabs, search, genre filters, and anime titles" width="90%" />

</div>

## Features

- **Download what you want.** Single episodes, whole seasons or series, movies, and manga chapters.
- **Work from the browser.** Search, pick episodes, follow the queue, and browse your library.
- **Stay up to date.** Turn on Auto-Sync to check for new episodes of the AniWorld titles in your library.
- **Choose your language.** Pick from the dubs and subs a title offers. If a stream host fails, the next one is tried.
- **Watch right away.** From the terminal, play in mpv, or IINA on macOS, or together through Syncplay. Supports Anime4K, and AniSkip for AniWorld.
- **Connect other tools.** JSON API, Python package, Discord request bot, and webhooks.
- **Make it yours.** File naming, custom CSS themes, background shaders, local accounts, and OIDC login.

<table>
  <tr>
    <td width="50%"><img src="https://github.com/phoenixthrush/AniWorld-Downloader/blob/models/.github/assets/webui-episodes.webp?raw=true" alt="Episode selection with languages and stream hosts" /></td>
    <td width="50%"><img src="https://github.com/phoenixthrush/AniWorld-Downloader/blob/models/.github/assets/webui-queue.webp?raw=true" alt="Download queue" /></td>
  </tr>
  <tr>
    <td align="center">Pick episodes, language, and host</td>
    <td align="center">Follow the download queue</td>
  </tr>
  <tr>
    <td width="50%"><img src="https://github.com/phoenixthrush/AniWorld-Downloader/blob/models/.github/assets/webui-library.webp?raw=true" alt="Library of downloaded titles" /></td>
    <td width="50%"><img src="https://github.com/phoenixthrush/AniWorld-Downloader/blob/models/.github/assets/terminal-menu.webp?raw=true" alt="Interactive terminal menu" /></td>
  </tr>
  <tr>
    <td align="center">Browse your library</td>
    <td align="center">Or stay in the terminal</td>
  </tr>
</table>

## Quick Start

### Python

Requires [Python 3.11 or newer](https://www.python.org/downloads/). On Windows, use Python 3.13 or older if you want the terminal menu.

```bash
python -m pip install -U aniworld
aniworld -w
```

The Web UI opens at [localhost:8080](http://localhost:8080). Run `aniworld` without options for the terminal menu, or pass a link to download it directly:

```bash
aniworld --no-menu --language "German Dub" "https://aniworld.to/anime/highschool-dxd/staffel-1/episode-1"
```

> [!NOTE]
> Video downloads need [FFmpeg](https://ffmpeg.org/download.html). On Windows, the app offers to install it in the terminal window it runs in. On macOS and Linux, install it yourself first.

### Docker

```bash
curl -O https://raw.githubusercontent.com/phoenixthrush/AniWorld-Downloader/models/docker-compose.yaml
mkdir -p Downloads
docker compose up -d
```

In Windows PowerShell, use `curl.exe` instead of `curl`.

The image includes FFmpeg and Chromium. Files are saved to `./Downloads`. Login is off by default, so read [remote access](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/docker#remote-access) before you run it on a shared network.

### Standalone

Builds for Windows, macOS, and Linux are on the [releases page](https://github.com/phoenixthrush/AniWorld-Downloader/releases/latest). They do not need Python.

## Supported Sites

| Site | Content | Web UI |
| --- | --- | --- |
| **AniWorld** | Anime and anime movies | On |
| **SerienStream** | Series | On |
| MegaKino | Movies and series | On |
| Filmo | Movies | On |
| FilmPalast | Movies and series | On |
| MangaFire | Manga | On |
| Moflix | Movies and series | Optional |
| Kinox | Movies and series | Optional |
| BurningSeries | Series | Optional |
| Hanime, HentaiTV, HentaiHaven | Adult animation | Optional |
| AnimeIDHentai | Adult animation | CLI and Python only |

AniWorld and SerienStream are the main focus. Optional sites are hidden in the Web UI until you enable them in the settings or in `.env`. The CLI and Python package accept links from all listed sites. For a FilmPalast series, the CLI downloads only the linked episode; select more in the Web UI.

Sites change without notice, so an integration can stop working until it is updated. [MangaFire is currently affected](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/supported-sites). See [supported sites](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/supported-sites) for link formats, languages, and stream hosts.

> [!NOTE]
> Upgrading from v5.8.5: keep space for a second copy of older MegaKino and FilmPalast episodes. Files without a source tag stay in place, and a verified copy is saved under the new series path. If that path already holds an unverified or different episode, choose another download folder. FilmPalast movies that may be English audio tagged as German get a separate `GERMAN` copy on the first German download.

## Documentation

| Guide | Covers |
| --- | --- |
| [Get started](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/quick-start) | Installation, updates, and external tools |
| [Web UI](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/web-ui) | Everyday use, accounts, and network access |
| [Command line](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/usage) | Options, examples, and manga formats |
| [Docker](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/docker) | Compose setup, updates, and permissions |
| [Automation](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/automation) | Auto-Sync, Discord bot, and webhooks |
| [Troubleshooting](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/troubleshooting) | Common problems and their fixes |

## Configuration and Integrations

Settings live in `~/.aniworld/.env`. Many can also be changed in the Web UI, but those marked **resets after restart** must be set in `.env` to last. The [configuration guide](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/configuration) explains every option, including file naming, CAPTCHA handling, and [account sessions with their risks](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/configuration#account-use-and-restrictions).

To build on the app, use the [HTTP API](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/http-api), the [Python API](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/python-api) with its [examples](https://github.com/phoenixthrush/AniWorld-Downloader/tree/models/examples), or [themes and shaders](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/theming).

## Contributing

Bug reports, fixes, and documentation improvements are welcome. Check the [open issues](https://github.com/phoenixthrush/AniWorld-Downloader/issues) first, then follow the [contributing guide](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/contributing) for setup and tests.

<a href="https://github.com/phoenixthrush/AniWorld-Downloader/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=phoenixthrush/AniWorld-Downloader" alt="AniWorld Downloader contributors" />
</a>

## Community Projects

Made by other developers and not reviewed by this project, so please use them with care.

- [Jellyfin-AniWorld-Downloader](https://github.com/SiroxCW/Jellyfin-AniWorld-Downloader) by SiroxCW: browse and download from Jellyfin.
- [aniworld-themes](https://github.com/SiroxCW/aniworld-themes) by SiroxCW: themes and background shaders for the Web UI.
- [AniSeerr](https://github.com/Yezun-hikari/AniSeerr) by Yezun-hikari: connect Seerr requests to AniWorld Downloader.
- [AniBridge](https://github.com/Zzackllack/AniBridge) by Zzackllack: connect supported catalogues to automation tools.
- [AniLoader](https://github.com/WimWamWom/AniLoader) by WimWamWom: a web-based download manager with automation.
- [anidl-renamer](https://github.com/eierman324/anidl-renamer) by eierman324: a userscript that generates rename scripts from episode titles in the Web UI.
- [MediathekView branch](https://github.com/eierman324/AniWorld-Downloader/tree/feature/mediathekview) by eierman324: download from German, Austrian, and Swiss public broadcasters.

## Credits

Built with [FFmpeg](https://ffmpeg.org/), [mpv](https://github.com/mpv-player/mpv), [IINA](https://github.com/iina/iina), [Syncplay](https://github.com/Syncplay/syncplay), [Anime4K](https://github.com/bloc97/Anime4K), [AniSkip](https://api.aniskip.com/docs), [Tenrai API](https://api.tenrai.org/documentation), [flag-icons](https://github.com/lipis/flag-icons), [new-domain-check](https://github.com/Yezun-hikari/new-domain-check), and user agent data from [fake-useragent](https://github.com/fake-useragent/fake-useragent).

## Support

Read the [troubleshooting guide](https://www.phoenixthrush.com/AniWorld-Downloader-Docs/troubleshooting), open an [issue](https://github.com/phoenixthrush/AniWorld-Downloader/issues), or ask on [Discord](https://discord.gg/BfDvrKd8V5). You can also write to [contact@phoenixthrush.com](mailto:contact@phoenixthrush.com).

If the project is useful to you, a star, a contribution, or a [donation](https://github.com/sponsors/phoenixthrush) is always appreciated. Thanks for being part of it. <3

## Legal

AniWorld Downloader is an independent client-side tool. It is not affiliated with the supported sites or stream providers and hosts no content. You are responsible for how you use it and for following the laws and terms that apply where you live. The project is provided "as is". Its maintainers are not responsible for third-party content, external links, or the availability, accuracy, legality, or reliability of outside services. Questions about content belong to the service that hosts it.

Released under the [MIT License](https://github.com/phoenixthrush/AniWorld-Downloader/blob/models/LICENSE).
