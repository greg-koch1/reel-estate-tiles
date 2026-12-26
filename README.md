# Reel Estate map tiles

Weekly-built [PMTiles](https://github.com/protomaps/PMTiles) archives of Colorado's static map layers for
[Reel Estate](https://greg-koch1.github.io/Reel-Estate/), published at **https://greg-koch1.github.io/reel-estate-tiles/**.
The app reads `tiles.json` there, then fetches only the parts of each archive it needs with HTTP byte ranges.

The tiles live in their own repository because each repository has one Pages site, deployed whole. The app's site redeploys every hour
for its data files, which would re-upload the tiles each time and change every file's ETag, so browsers would throw away their cached
tiles hourly. This site changes once a week and is on the same `greg-koch1.github.io` origin as the app, so no CORS setup is needed.

## Archives

| Archive | Layers | Zooms | Source |
|---|---|---|---|
| `streams` | `flowlines`: every NHDPlus HR flowline (gnis_name, fcode, slope, qama, streamorde). Small unnamed ones (order 1–2) start at zoom 13 | 9–14 | USGS NHDPlus HR |
| `temps` | `temps`: modeled August stream temperature (s1_93_11, gnis_name) | 8–13 | USFS NorWeST |
| `trails` | `usfs`, `nps` and `tnm` trails and `mvum` forest roads, with the fields the app reads. Winter-only routes are left out of `usfs` and `tnm`; `tnm` has only the trails the other two don't (BLM, state, local), with `name` and `trailnumber`, segments joined end to end | 9–14 | USFS, NPS, USGS |
| `land` | `sma`: surface management agency (ADMIN_AGENCY_CODE, ADMIN_UNIT_NAME), simplified to about 2 m | 5–13 | BLM |
| `fedland` | `fedland`: federal units by name for the app's spot card (FeatClass, Mang_Name, Des_Tp, Unit_Nm, as PAD-US writes them), simplified to about 2 m. For looking up a point, not for drawing: units overlap, and every one is whole in every tile it touches | 13 | USGS PAD-US |
| `cpw` | `cutthroat` and `native` habitat, `regs_streams`, `regs_lakes`, `regs_properties`, `regs_ends`, `cpw_land` (PropName, PropType, CPW_URL) | 6–14 (habitat and regulations from 7) | CPW |
| `wildlife` | `wildlife`: the app's 33 CPW species layers in one, each feature tagged with its CPW layer id `lid` (mule deer left out of 34 and 40) | 5–12 | CPW |
| `roads` | `highways` and `roads`: route numbers, road names and Forest Service road numbers for labels, segments joined end to end | 7–14 (local roads from 12) | USGS NTD |

Field names keep their original case. File names carry the build's UTC date and time (`streams-20261207-1117.pmtiles`), so a browser never mixes two builds.

`tiles.json`:

```json
{"v": 1, "built": "2026-12-05T17:25:41.804Z",
 "archives": {"streams": {"file": "streams-20261205-1725.pmtiles", "bytes": 218340764, "minzoom": 9, "maxzoom": 14, "bounds": [-109.1, 36.95, -102, 41.05],
   "title": "Streams", "about": "…", "attribution": "USGS NHDPlus High Resolution", "built": "2026-12-05T17:25:41.804Z",
   "layers": {"flowlines": {"count": 1014686, "fields": ["fcode", "gnis_name", "qama", "slope", "streamorde"], "source": "https://hydro.nationalmap.gov/…/MapServer/3"}}}, …},
 "status": {"streams": {"state": "built", "seconds": 1133}, "temps": {"state": "kept", "why": "HTTP 500"}, …}}
```

(`bounds` here is illustrative; each archive's is read from what tippecanoe made. A `why` names the layer when the archive has several,
such as `usfs: HTTP 503`.)

`status` says what happened to each archive this run: `built`; `kept` (a source failed, came back empty, or shrank by more than half,
so last week's archive was copied over, and its entry keeps its own `built` date); `current` (not rebuilt in a partial run, or
`streams`, `roads` or `fedland` between their 28-day rebuilds); or `missing`
(failed with nothing to keep, so it's left out of `archives`).

`fedland` is checked harder than the rest. PAD-US's service allows 60 big-shape requests a minute for everyone together and answers 429
past that, so its records are asked for five at a time, one batch after another, with waits of over a minute (up to 15 for one request,
and none after the build's first hour). The number of records must match the service's own count, and each must be found again in the
finished archive. (PAD-US has a few slivers of zero acres along its units' edges. One with no shape even at full detail is counted as
`empty` in `tiles.json`, one with under 500 square meters in Colorado's box, too thin for the
tiles, as `slivers`.) If any of that fails, the published
archive is kept; with none to keep, the whole build fails and nothing is published. Its query is `PADUS_SPOT` in `build/tiles.mjs`, the
same as `RD.PADUS_SPOT` in the app's page: change them together.

USGS's National Digital Trails also hold copies of the Forest Service's and Park Service's trails, so the `tnm` layer asks only for the
records other agencies sent in (`sourceoriginator`), and each trail is in the archive once. (`primarytrailmaintainer` would be the wrong
field: it also drops 32 miles of the Continental Divide Trail.) USGS cuts trails into pieces too short to hold a label, so pieces with the
same name and number are joined; `lines` in `tiles.json` is how many are left, and `count` stays the number of records at the source. A name that is only
"Unknown", "Unnamed" or "No name" is dropped, and one that is only digits is written as a number ("#030"). A trail without a name stays.

The Forest Service's Motor Vehicle Use Map service can hold an old copy of a district's roads next to the current one. In December 2026 it
held Canyon Lakes Ranger District's (829 records over Colorado, marked `clrd` in `securityid`), with other open dates, so the `mvum` layer
leaves those out (`MVUMWHERE` in `build/tiles.mjs`, the same as `RD.MVUMWHERE` in the app's page: change them together). Rogue River-Siskiyou
(Oregon) and Prescott (Arizona) have repeated records too. To notice the next one, the build looks for a road number drawn over itself in one
ranger district with different dates: the run shows a warning with the districts and numbers, `twice` in `tiles.json` is how many roads, and
the archive is still published.

A layer can name a backup copy of its source. The `nps` trails do: the federal GeoPlatform copy, from September 2026, is used when
the Park Service service fails or shrinks by more than half. In December 2026 that service lost about two thirds of the country's
trails, Rocky Mountain National Park's among them. A layer built from its backup carries `backup` (why) and `source` (the copy) in
`tiles.json`, and the run shows a warning.

## How it runs

`.github/workflows/tiles.yml`, every Monday at 4:17 am Denver time, by hand from the Actions tab, and on pushes that change the build:

1. **build:** builds tippecanoe 2.79.0 (cached), runs the offline tests, then `node build/tiles.mjs --out _site`. Each layer is
   downloaded by object id in batches through the agencies' ArcGIS REST services (the million streams are listed one 0.5° cell at a
   time) and handed to tippecanoe. A failed request is tried again after 4, 12, 36 and 108 s, and a listing cell or batch that keeps
   failing is asked for in smaller pieces. USGS's hydro service struggles with the million streams (on December 5, 2026 it answered
   HTTP 504 on two of three runs) and NHDPlus HR hasn't changed since 2022, so the streams are rebuilt only every 28 days and copied in
   between. A weekly run takes about 5 minutes, one that rebuilds the streams about 20.
2. **deploy:** publishes `_site` to Pages.
3. **check:** `build/check.mjs` opens the site in Chrome and reads every archive back with the browser's own `fetch` and byte ranges:
   header, metadata, root directory, the last bytes of the file, and the tile at Big South trailhead on the Cache la Poudre. It fails
   the run if a range comes back wrong (not 206, compressed, or the wrong length) or the archive doesn't read. The run's summary page
   shows what it found. It also pushes an empty commit when the repository has been quiet for 45 days, since GitHub pauses scheduled
   workflows after 60 days without activity.
4. **r2:** uploads the same files to the Cloudflare R2 bucket `reel-estate-tiles`, which serves them at
   **https://tiles.topotrout.com/** for the app on topotrout.com: the archives first (cached for a year, since their names never repeat),
   then `index.html`, then `tiles.json` (not cached), so it never names a file that isn't there yet. It sets the bucket's CORS policy
   from `r2/cors.json` (GET and HEAD from topotrout.com, www.topotrout.com and dev.topotrout.com, the development copy; the `Range`
   header allowed, `Content-Range` and the other headers the reader checks exposed), then runs the same check against
   tiles.topotrout.com from a page on topotrout.com, so the CORS policy is tested too (`check.mjs --from`).
   A change to `r2/` runs the separate **Tiles CORS policy** workflow (`.github/workflows/cors.yml`) instead of a tiles build: it checks
   the file (`node --test r2/cors.test.mjs`), sets the policy and reads the archives from a page on topotrout.com and on dev.topotrout.com. It needs the repository secrets `CLOUDFLARE_API_TOKEN` (Workers R2 Storage: Edit) and
   `CLOUDFLARE_ACCOUNT_ID`, and it runs apart from the Pages deploy, so a Cloudflare problem never holds up the GitHub Pages copy.
   R2's free tier covers this (10 GB stored; the bucket grows by the archives each rebuild makes, about 0.2 GB a week, so old dated
   archives should be cleared out now and then).

To rebuild only some archives, run the workflow by hand with, for example, `land,cpw`; the others are copied from the site as they are.
Naming `streams`, `roads` or `fedland` there rebuilds it even before its 28 days are up.

## Aerial test

[`aerial/`](aerial/README.md) is separate from the weekly build: Python tools that cut USDA NAIP 2023 aerial photos of Larimer County into three
PMTiles archives (zooms 17, 18 and 19) on a PC and upload them to the same R2 bucket, under `aerial/`. Only dev.topotrout.com uses them.
They aren't in `tiles.json`, the weekly build never touches them, and no workflow runs for that folder.

## Running it locally

```sh
node build/tiles.mjs --out _site                     # needs tippecanoe on the PATH (or TIPPECANOE=/path/to/tippecanoe)
TIPPECANOE=/path/to/tippecanoe node --test test/tiles.test.mjs
node build/check.mjs https://greg-koch1.github.io/reel-estate-tiles/   # needs: npm install --no-save playwright
```

The tests use stand-in services and a stand-in site (`test/fixtures.mjs`), build all eight archives with the real tippecanoe, and read
them back with `build/pmtiles-read.mjs` (a small PMTiles and vector-tile reader, checked against `tippecanoe-decode`). With Playwright
installed they also run the browser check against a local server, including servers that ignore ranges or compress them.

## Sources and terms

- Streams: USGS NHDPlus High Resolution, public domain. Stream temperatures: USDA Forest Service NorWeST.
- Trails and roads: USDA Forest Service trails and Motor Vehicle Use Map, National Park Service trails, USGS National Digital Trails.
- Land status: Bureau of Land Management Surface Management Agency data, public domain. BLM asks to be cited and for changes to be
  described: the boundaries here are simplified to about 2 m. These data are neither legal documents nor land surveys.
- Federal land names: U.S. Geological Survey (USGS) Gap Analysis Project (GAP), 2025, Protected Areas Database of the United States
  (PAD-US) 4.1: U.S. Geological Survey data release, https://doi.org/10.5066/P96WBCHS. Public domain. Boundaries simplified to about 2 m.
- Habitat, special regulations, public access properties and wildlife: Colorado Parks and Wildlife. These maps are a product and property
  of CPW; interpret them with care, and they do not replace field studies.
