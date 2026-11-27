# Night Planner

**A one-page imaging plan for any night, from your site, with your gear.**

Night Planner makes a self-contained HTML page listing the deep-sky targets worth shooting on a given night. For each target you get:

- the **imaging window**: time above your altitude threshold during darkness *and* above your real horizon
- **transit time** and altitude, which is also your meridian-flip time
- the **nearest bright star** for focusing and syncing
- **moon impact**: phase, how much of the window the moon is up, and its distance from the target
- which of **your rigs** fits the target best, and the suggested filters
- a **thumbnail framed at that rig's field of view**, so you can see what you'd actually capture

It also gives automatic "primary prospects" per rig, a summary by rig, and lists of targets that are hidden by your horizon, out of season, or never high enough from your latitude. The page works offline once it's made, so you can take it to a dark site.

Inspired by ArtCentrics' *Prospective Imaging Objects* plan, generalised for both hemispheres and any equipment.

## Install

You need Python 3.9 or newer.

```bash
git clone <this repo> nightplan
cd nightplan
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip install -r requirements.txt
```

## Set up

```bash
.venv/bin/python nightplan.py init
```

This writes `config.toml`. Open it in a text editor and fill in:

- **`[[site]]`**: name, latitude, longitude, elevation, time zone (an IANA name such as `Europe/London` or `Pacific/Auckland`). Add as many sites as you like.
- **`[[rig]]`**: focal length (after any reducer), sensor width and height in mm, and pixel size in µm. Optionally add the filter names to show for narrowband and broadband targets.
- **`[thresholds]`**: altitude limits. The defaults are 45°, falling back to 30°, 25° and 15° for targets that never get that high.

To use your horizon, put its `.hrz` files in `horizons/<site key>/`. See [horizons/README.md](horizons/README.md) for the format.

## Use

| To… | Run |
|---|---|
| Plan tonight | `.venv/bin/python nightplan.py` |
| Plan tomorrow | `.venv/bin/python nightplan.py tomorrow` |
| Plan a specific night | `.venv/bin/python nightplan.py 2027-01-14` |
| Pick a night: darkness and moon for the next 30 nights | `.venv/bin/python nightplan.py outlook 30` |
| Plan another site | add `--site dark-site` |
| Plan each month's new moon | `.venv/bin/python nightplan.py 2027-03` or `… 2027` for the whole year |

Dates are the local date of the evening the night starts. Before 9 am, "tonight" means the night just gone.

Pages are saved in `plans/` and a single-night plan opens in your browser.

**Other options:**

| Option | What it does |
|---|---|
| `--config FILE` | Use a config file other than the default |
| `--horizon FILE` | Merge an extra horizon file for this run only |
| `--md` | Also write a Markdown copy |
| `--out FOLDER` | Save pages somewhere else |
| `--no-open` | Don't open the page in the browser |
| `--link-thumbs` | Link thumbnails instead of embedding them (smaller file, but needs internet to view) |
| `--no-thumbs` | Skip thumbnails |

**Shortcut (macOS/Linux):** add this line to `~/.zshrc` or `~/.bashrc`:

```bash
alias nightplan='/path/to/nightplan/.venv/bin/python /path/to/nightplan/nightplan.py --config /path/to/nightplan/config.toml'
```

## How it decides

- **Darkness.** It uses astronomical darkness (Sun 18° below the horizon). At high latitudes in summer, where that never happens, it falls back to nautical, then civil twilight, and says so at the top of the page.
- **Windows.** A target counts while it's above the altitude threshold *and* your horizon. Time it spends behind the horizon is shown on its card.
- **Groups.** Targets are grouped by when they're up: all night, evening (catch early), middle of the night, or morning risers.
- **Rig choice.** Each target gets the rig with the smallest field that holds it, meaning the target is at most 60% of the field's short side. You can set `max_target_arcmin` per rig to override this.
- **Primary prospects.** These are the longest, highest windows for each rig, with nebulae and galaxies ranked ahead of clusters.
- **The night shifts.** Everything rises and transits about 4 minutes earlier each night.

## Targets

The catalogue has about 170 hand-picked targets covering both hemispheres. Positions come from the OpenNGC catalogue. To add a target, add a line to the `T = [ … ]` list in `nightplan.py`:

```python
("Display name", "NGC1234", None, None, size_arcmin, "G", "Note"),
```

The kind code is E for emission nebula or supernova remnant, P for planetary nebula, G for galaxy, C for cluster, and R for reflection or dark nebula. For objects without an NGC or IC number, give the RA and Dec as strings instead of `None, None` (J2000, `"hh:mm:ss"`, `"±dd:mm:ss"`).

Pull requests that add well-known targets are welcome.

## Credits and data

- **Positions:** [OpenNGC](https://github.com/mattiaverga/OpenNGC) (CC-BY-SA 4.0), through [PyOngc](https://github.com/mattiaverga/PyOngc).
- **Ephemerides:** [PyEphem](https://rhodesmill.org/pyephem/).
- **Thumbnails:** DSS2 colour and the Mellinger all-sky mosaic, through the CDS [hips2fits](https://alasky.cds.unistra.fr/hips-image-services/hips2fits) service. Acknowledge CDS / Aladin and HiPS2FITS if you publish them. Thumbnails are cached in `~/Library/Caches/nightplan` (macOS), `~/.cache/nightplan` (Linux) or `%LOCALAPPDATA%\nightplan\cache` (Windows).

Refraction is ignored, which matters only within a few degrees of the horizon. Treat the plan as a planning aid, not a pointing model.

## Licence

MIT. See [LICENSE](LICENSE).
