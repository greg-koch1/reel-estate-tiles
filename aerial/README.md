# TopoTrout Aerial: a local test for Larimer County

Cuts USDA NAIP 2023 aerial photos (30 cm) into web map tiles on this PC: zoom 17 for the whole county, zooms 18 and 19 only in strips around fishing water. `aerial.upload` puts the result in the R2 bucket under `aerial/`, where the Aerial base map on dev.topotrout.com reads it. The weekly tiles build knows nothing about it: its files aren't in `tiles.json`, and no workflow runs for this folder.

| What | Where |
|---|---|
| Code | `aerial/` in this repository, copied to `%USERPROFILE%\topotrout-aerial\code` to run |
| Python 3.12 environment | `%USERPROFILE%\topotrout-aerial\venv` (not `%LOCALAPPDATA%`: the Claude app redirects that folder to a private copy) |
| Data, logs, results | `E:\TopoTrout-Aerial\` (set `AERIAL_ROOT` to use another folder) |

## Running a step

From WSL, in the repository. This copies the code to Windows first, so use it after any change:

```sh
aerial/win.sh aerial.setup
```

From PowerShell, with the code already copied:

```powershell
cd $HOME\topotrout-aerial\code
..\venv\Scripts\python.exe -m aerial.setup
```

| Step | Command | What it does |
|---|---|---|
| 1. Setup | `aerial.setup` | checks drive E:, makes the folders, logs the CPU, memory, free space and versions to `logs\setup.log` |
| 2. Tile list | `aerial.strips` | downloads the inputs once to `larimer\sources`, writes the lists to `larimer\list`, checks Gate A |
| 3a. Photos | `aerial.scenes` | finds the NAIP photos, writes `larimer\list\scenes.json` |
| 3b. Pilot | `aerial.pilot` | cuts one photo's tiles with 4, 8 and 12 workers, checks Gate B, writes `larimer\report\pilot.json` |
| 3c. Cut | `aerial.cut --resume --background` | cuts every tile that isn't in `larimer\work` yet |
| 3d. Pack | `aerial.pack --background` | makes an archive for each zoom and reads every tile back; skips finished ones |
| Report | `aerial.report` | writes `larimer\report\report.md` and the before/after pictures |
| All of what is left | `aerial.finish --background` | waits for a running cut, then cut, pack and report |
| Viewer | `aerial.serve` | <http://127.0.0.1:8765/>, for this PC only |
| Upload | `aerial.upload` | puts the three archives and three small files in R2 and checks them (see below) |
| Tests | `pytest -q aerial/tests` | offline, about 30 seconds |

Tiles are made at WebP quality 75. To make others too, add for example `--quality 75 85` to `aerial.pilot`, `aerial.cut`, `aerial.pack`, `aerial.report` or `aerial.finish`. The viewer offers every quality it finds an archive for.

## Uploading

The key is an R2 API token (Object Read & Write, only the bucket `reel-estate-tiles`). This asks for its three values and saves them as the profile `topotrout-r2` in `%USERPROFILE%\.aws`, outside any repository:

```powershell
iex (Get-Content $HOME\topotrout-aerial\code\aerial\r2-key.ps1 -Raw)
```

| Command | What it does |
|---|---|
| `aerial.upload --check` | sees that the key works |
| `aerial.upload --dry-run` | lists what would go up; needs no key |
| `aerial.upload` | uploads, compares sizes and random byte ranges with the files here, then reads `https://tiles.topotrout.com/aerial/` as a browser on each site would. Running it again sends only the archives that are missing |
| `aerial.upload --cleanup` | lists weekly archives that `tiles.json` no longer names and that are over 7 days old, with a code; deletes nothing |
| `aerial.upload --cleanup --delete CODE` | deletes exactly the list that code stands for |

It writes only under `aerial/`:

| Object | Cached for |
|---|---|
| `aerial-larimer-z17-q75-<stamp>.pmtiles`, and the same for 18 and 19; the stamp is when the archives were finished, in UTC | a year: a new build has a new name |
| `larimer.geojson`: the county outline, simplified to about 10 m | 5 minutes |
| `photos-larimer.geojson`: each photo's footprint, id and flight date | 5 minutes |
| `aerial.json`: names the files above, with sizes, tile counts, dates and the credit. It goes up last | 5 minutes |

## Carrying on after a restart

Every step skips what is done, so this one command always picks up where things stopped:

```powershell
cd $HOME\topotrout-aerial\code; ..\venv\Scripts\python.exe -m aerial.finish --background
```

Steps started with `--background` run without a window. Progress is in `E:\TopoTrout-Aerial\logs`. The PC is kept awake while they run, but closing a laptop's lid can still put it to sleep; the run carries on when it wakes. To stop one, end its `python.exe` in Task Manager: at most about 20 seconds of tiles are cut again.

## How the tiles are made

- One worker takes a block of 16 x 16 tiles from one photo, reads only the 512 px photo blocks under it, and cuts it. Workers never write to the drive; the main process does.
- A tile comes from the photo that holds all of it and whose center is nearest. Pixels that are 0 in all four bands are filled from the next photo.
- The Planetary Computer token stays in memory. Everything after `?` in a photo's address is removed from logs and error messages.

## Making the environment again

```powershell
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m venv $HOME\topotrout-aerial\venv
& $HOME\topotrout-aerial\venv\Scripts\python.exe -m pip install -r $HOME\topotrout-aerial\code\aerial\requirements.txt
```

## Gate A on Dec 24, 2026

Counts without CPW's lakes and spots, against the earlier measurement:

| Zoom | 100 m | 101.5 m (used) | Expected | Allowed |
|---|---|---|---|---|
| 19 | 365,755 (-8.1%) | 398,929 (+0.2%) | 397,997 | 7% |
| 18 | 110,987 (-6.6%) | 118,509 (-0.3%) | 118,815 | 7% |
| 17 | 127,834 (+0.7%) | same | 127,000 | 5% |

At 100 m, the cells two over and one down from a water cell miss "100 m + half a cell edge" by 0.13 to 1.29 m. Greg chose 101.5 m, which includes them; any width up to 134 m gives the same cells.
