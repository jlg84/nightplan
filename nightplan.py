#!/usr/bin/env python3
"""Night Planner — prospective imaging objects for any site, any night.

A printable/offline night plan for astrophotographers, inspired by ArtCentrics'
"Prospective Imaging Objects": imaging windows above your altitude threshold *and*
your real horizon, transit times, nearest bright star for focus/sync, moon impact,
a best-fit rig for each target, and a thumbnail framed at that rig's field of view.

Usage:
  python3 nightplan.py init             write config.toml to fill in (first run)
  python3 nightplan.py                  plan for tonight (opens in your browser on a Mac)
  python3 nightplan.py tomorrow         plan for tomorrow night
  python3 nightplan.py 2027-01-14       plan for a specific night (local evening date)
  python3 nightplan.py 2027-01          plan for that month's new-moon night
  python3 nightplan.py 2027             one plan per month for the whole year
  python3 nightplan.py outlook 30       darkness + moon for the next 30 nights, to pick one
Options: --config FILE, --site KEY, --horizon FILE, --md, --out FOLDER, --no-open, --no-thumbs, --link-thumbs

Needs: Python 3.9+, pip install -r requirements.txt  (ephem, pyongc, tomli on Python < 3.11)
"""
import json, math, os, sys, re, html, base64, hashlib, subprocess, urllib.parse, urllib.request, concurrent.futures, datetime as dt
import ephem, ephem.stars
from pyongc import ongc

# ---------- configuration ----------
try:
    import tomllib
except ModuleNotFoundError:            # Python < 3.11
    import tomli as tomllib
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_DIR = HERE
CONFIG_SEARCH = [os.path.join(os.getcwd(), "config.toml"), os.path.join(HERE, "config.toml"),
                 os.path.expanduser("~/.config/nightplan/config.toml")]
CFG = {}
SITES, RIGS = {}, []
SITE = None
LAT, LON, ELEV = "0", "0", 0
ZONE = ZoneInfo("UTC")
HIGH, MID, LOW, VLOW = 45, 30, 25, 15
HORIZON = [0.0] * 720                  # altitude every 0.5° of azimuth
HORIZON_FILES = []
THUMB_W = 360

def rig(code, name, fl, sx, sy, px, **extra):
    fx = math.degrees(sx / fl) * 60; fy = math.degrees(sy / fl) * 60
    return dict(code=code, name=name, fl=fl, fov=(round(fx, 1), round(fy, 1)),
                scale=round(206.265 * px / fl, 2), **extra)

def load_config(path=None):
    global CFG, SITES, RIGS, HIGH, MID, LOW, VLOW, THUMB_W, CONFIG_DIR
    cands = [path] if path else CONFIG_SEARCH
    for p in cands:
        if p and os.path.exists(p):
            with open(p, "rb") as f: CFG = tomllib.load(f)
            CONFIG_DIR = os.path.dirname(os.path.abspath(p))
            break
    else:
        sys.exit("No config.toml found. Run  python3 nightplan.py init  and fill it in"
                 + (f" (looked for {path})" if path else ""))
    try:
        for st in CFG["site"]:
            SITES[st["key"]] = dict(title=st.get("name", st["key"]), lat=float(st["latitude"]), lon=float(st["longitude"]),
                                    elev=float(st.get("elevation_m", 0)), tz=st["timezone"],
                                    horizons=st.get("horizon_files", []), default=st.get("default", False))
        for r in CFG["rig"]:
            RIGS.append(rig(r["code"], r["name"], float(r["focal_length_mm"]), float(r["sensor_width_mm"]),
                            float(r["sensor_height_mm"]), float(r["pixel_um"]),
                            narrowband=r.get("narrowband", ""), broadband=r.get("broadband", ""),
                            max_target=r.get("max_target_arcmin"), picks=int(r.get("picks", 2)),
                            assign=r.get("assign", True)))
    except KeyError as e:
        sys.exit(f"config.toml is missing {e} — compare it with config.example.toml")
    if not SITES or not RIGS: sys.exit("config.toml needs at least one [[site]] and one [[rig]]")
    th = CFG.get("thresholds", {})
    HIGH, MID, LOW, VLOW = (th.get(k, d) for k, d in (("high", 45), ("mid", 30), ("low", 25), ("lowest", 15)))
    THUMB_W = int(CFG.get("output", {}).get("thumbnail_width", 360))
    # rigs used for assignment, smallest field first
    RIGS.sort(key=lambda r: r["fov"][0] * r["fov"][1])

def default_site():
    return next((k for k, v in SITES.items() if v["default"]), next(iter(SITES)))

def _read_hrz(path):
    pts = []
    for line in open(path, encoding="utf-8", errors="replace"):
        line = line.split("#", 1)[0].strip()
        if not line: continue
        bits = line.replace(",", " ").replace(";", " ").split()
        try: pts.append((float(bits[0]) % 360, float(bits[1])))
        except (ValueError, IndexError): continue
    return sorted(pts)

def _interp(pts, az):
    if not pts: return 0.0
    if len(pts) == 1: return pts[0][1]
    ext = [(pts[-1][0] - 360, pts[-1][1])] + pts + [(pts[0][0] + 360, pts[0][1])]
    for (a0, h0), (a1, h1) in zip(ext, ext[1:]):
        if a0 <= az <= a1:
            return h0 if a1 == a0 else h0 + (h1 - h0) * (az - a0) / (a1 - a0)
    return 0.0

def set_site(name, extra_files=()):
    """Select a site: coordinates, time zone, and its horizon files merged (highest wins)."""
    global SITE, LAT, LON, ELEV, ZONE, HORIZON, HORIZON_FILES
    import glob
    if name not in SITES: sys.exit(f"Unknown site {name!r}; config.toml has: {', '.join(SITES)}")
    SITE = name; st = SITES[name]
    LAT, LON, ELEV = str(st["lat"]), str(st["lon"]), st["elev"]
    ZONE = ZoneInfo(st["tz"])
    files = []
    for pat in st["horizons"]:
        p = pat if os.path.isabs(pat) else os.path.join(CONFIG_DIR, os.path.expanduser(pat))
        files += sorted(glob.glob(os.path.expanduser(p)))
    files += sorted(glob.glob(os.path.join(CONFIG_DIR, "horizons", name, "*.hrz")))
    files += list(extra_files)
    files = list(dict.fromkeys(files))
    curves = [p for p in (_read_hrz(f) for f in files) if p]
    HORIZON_FILES = [os.path.basename(f) for f in files]
    HORIZON = [max([_interp(c, i / 2) for c in curves] or [0.0]) for i in range(720)]

def horizon_alt(az_deg):
    x = (az_deg % 360) * 2; i = int(x); f = x - i
    return HORIZON[i % 720] * (1 - f) + HORIZON[(i + 1) % 720] * f

def lat_label():
    lat = float(LAT)
    return f"{abs(lat):.0f}°{'S' if lat < 0 else 'N'}"

# ---------- extra southern stars missing from ephem's (northern-heavy) list ----------
EXTRA_STARS = {
    "Beta Hydri": ("00:25:45", "-77:15:15", 2.8), "Alpha Hydri": ("01:58:46", "-61:34:12", 2.9),
    "Alpha Tucanae": ("22:18:30", "-60:15:35", 2.9), "Alpha Doradus": ("04:33:60", "-55:02:42", 3.3),
    "Beta Doradus": ("05:33:38", "-62:29:24", 3.8), "Alpha Pictoris": ("06:48:11", "-61:56:29", 3.3),
    "Gamma Velorum": ("08:09:32", "-47:20:12", 1.8), "Delta Velorum": ("08:44:42", "-54:42:30", 2.0),
    "Iota Carinae": ("09:17:05", "-59:16:31", 2.2), "Theta Carinae": ("10:42:57", "-64:23:40", 2.7),
    "Phact (Alpha Columbae)": ("05:39:39", "-34:04:27", 2.6), "Alpha Reticuli": ("04:14:25", "-62:28:26", 3.3),
    "Gamma Hydri": ("03:47:14", "-74:14:20", 3.2), "Beta Gruis": ("22:42:40", "-46:53:05", 2.1),
    "Pi Puppis": ("07:17:09", "-37:05:51", 2.7), "Alpha Fornacis": ("03:12:05", "-28:59:15", 3.9),
    "Alpha Sculptoris": ("00:58:36", "-29:21:27", 4.3),
}
SKIP = {"Formalhaut", "Etamin", "Albereo", "Alcaid", "Gienah Corvi", "Alcor", "Atlas", "Electra",
        "Maia", "Merope", "Taygeta", "Alcyone", "Polaris"}

def star_list():
    out = []
    for n in ephem.stars.stars:
        if n in SKIP: continue
        s = ephem.star(n); s.compute("2026/12/9", epoch="2000")
        out.append((n, float(s.a_ra), float(s.a_dec), round(s.mag, 1)))
    for n, (ra, de, m) in EXTRA_STARS.items():
        out.append((n, float(ephem.hours(ra)), float(ephem.degrees(de)), m))
    return out

def sep(ra1, de1, ra2, de2):
    return math.degrees(float(ephem.separation((ra1, de1), (ra2, de2))))

# ---------- targets ----------
# (name, catalogue id or None, ra, dec (if no catalogue), size arcmin, kind, notes)
# kind: E=emission/SNR (narrowband), P=planetary (narrowband), G=galaxy, C=cluster,
#       R=reflection/dark (broadband)
T = [
 ("Helix Nebula", "NGC7293", None, None, 25, "P", "Big faint OIII shell — long HOO integration"),
 ("Sculptor Galaxy", "NGC253", None, None, 28, "G", "Bright edge-on spiral"),
 ("NGC 300", "NGC300", None, None, 22, "G", "Low surface brightness face-on spiral"),
 ("NGC 55 (String of Pearls)", "NGC55", None, None, 32, "G", "Edge-on Magellanic barred spiral"),
 ("NGC 7793", "NGC7793", None, None, 9, "G", "Flocculent Sculptor Group spiral"),
 ("NGC 247 (Needle's Eye)", "NGC247", None, None, 21, "G", "Pair with NGC 253 nights"),
 ("47 Tucanae", "NGC104", None, None, 31, "C", "Second-brightest globular; short subs for the core"),
 ("Small Magellanic Cloud", None, "00:52:44", "-72:49:43", 320, "G", "Wide field incl. 47 Tuc & NGC 362"),
 ("NGC 346 (SMC)", "NGC346", None, None, 14, "E", "Brightest SMC star-forming region"),
 ("NGC 602 (SMC)", "NGC602", None, None, 6, "E", "Small; suits long focal lengths"),
 ("NGC 362", "NGC362", None, None, 13, "C", "Globular beside the SMC"),
 ("Skull Nebula", "NGC246", None, None, 4, "P", "Planetary in Cetus"),
 ("NGC 288", "NGC288", None, None, 13, "C", "Loose globular next to NGC 253"),
 ("NGC 613", "NGC613", None, None, 5.5, "G", "Barred spiral in Sculptor"),
 ("NGC 134", "NGC134", None, None, 8.5, "G", "Edge-on-ish spiral in Sculptor"),
 ("NGC 1097", "NGC1097", None, None, 9.3, "G", "Barred spiral with jets & companion"),
 ("Fornax Cluster core", None, "03:37:00", "-35:40:00", 90, "G", "NGC 1399/1404/1387, NGC 1365 at the edge"),
 ("Great Barred Spiral", "NGC1365", None, None, 12, "G", "Showpiece barred spiral"),
 ("Fornax A", "NGC1316", None, None, 12, "G", "Dusty merger remnant"),
 ("NGC 1300", "NGC1300", None, None, 6.2, "G", "Classic barred spiral (Eridanus)"),
 ("NGC 1313 (Topsy Turvy)", "NGC1313", None, None, 9, "G", "Starburst barred spiral in Reticulum"),
 ("NGC 1566 (Spanish Dancer)", "NGC1566", None, None, 8.3, "G", "Grand-design Seyfert spiral"),
 ("NGC 1672", "NGC1672", None, None, 6.6, "G", "Barred spiral in Dorado"),
 ("NGC 1512 / 1510", "NGC1512", None, None, 8.9, "G", "Ring galaxy pair"),
 ("NGC 1532 / 1531", "NGC1532", None, None, 12.6, "G", "Interacting edge-on pair"),
 ("NGC 1851", "NGC1851", None, None, 11, "C", "Compact globular in Columba"),
 ("M79", "NGC1904", None, None, 9.6, "C", "Globular in Lepus"),
 ("NGC 1261", "NGC1261", None, None, 6.9, "C", "Globular in Horologium"),
 ("Cleopatra's Eye", "NGC1535", None, None, 0.8, "P", "Tiny bright planetary; long focal length"),
 ("Witch Head Nebula", "IC2118", None, None, 180, "R", "Faint reflection nebula; dark site"),
 ("Spirograph Nebula", "IC418", None, None, 0.2, "P", "Very small; long focal length, short subs"),
 ("Large Magellanic Cloud", None, "05:23:34", "-69:45:22", 640, "G", "Whole-cloud wide field"),
 ("Tarantula Nebula", "NGC2070", None, None, 40, "E", "Brightest LMC region; 0.5–1° field ideal"),
 ("N44 Superbubble", None, "05:22:12", "-67:56:00", 12, "E", "LMC bubble around NGC 1929"),
 ("N11 (NGC 1763 complex)", "NGC1763", None, None, 20, "E", "Second-largest LMC HII complex"),
 ("NGC 2014 / 2020", "NGC2014", None, None, 12, "E", "Cosmic Reef — LMC"),
 ("NGC 1850", "NGC1850", None, None, 3.4, "C", "Double cluster in the LMC bar"),
 ("Orion Nebula + Running Man", "NGC1976", None, None, 65, "E", "Short + long subs for HDR"),
 ("Horsehead & Flame", "IC434", None, None, 70, "E", "Ha + RGB; Alnitak in frame"),
 ("Orion's Belt region", None, "05:38:00", "-01:50:00", 300, "E", "Belt, M42, Barnard's Loop arc"),
 ("Barnard's Loop", None, "05:27:00", "-04:00:00", 600, "E", "Needs Ha + very wide lens"),
 ("M78", "NGC2068", None, None, 8, "R", "Reflection nebula; broadband"),
 ("Rosette Nebula", "NGC2237", None, None, 80, "E", "Large; check it fits your field"),
 ("Cone / Christmas Tree", "NGC2264", None, None, 40, "E", "Cone, Fox Fur and Christmas Tree region"),
 ("Thor's Helmet", "NGC2359", None, None, 15, "E", "Wolf-Rayet bubble; HOO"),
 ("Seagull Nebula", "IC2177", None, None, 120, "E", "Whole bird ~2°; the head (IC 2177) alone is ~20′"),
 ("Dolphin Nebula (Sh2-308)", None, "06:54:13", "-23:56:00", 40, "E", "Faint OIII bubble; long HOO"),
 ("M41", "NGC2287", None, None, 38, "C", "Open cluster below Sirius"),
 ("M47 / M46 + NGC 2438", "NGC2437", None, None, 40, "C", "PN inside M46"),
 ("M93", "NGC2447", None, None, 22, "C", "Open cluster in Puppis"),
 ("NGC 2440", "NGC2440", None, None, 1.2, "P", "Small bright planetary"),
 ("Skull & Crossbones", "NGC2467", None, None, 15, "E", "Puppis HII region"),
 ("NGC 2477", "NGC2477", None, None, 27, "C", "Rich open cluster in Puppis"),
 ("NGC 2516", "NGC2516", None, None, 30, "C", "Southern Beehive"),
 ("Toby Jug Nebula", "IC2220", None, None, 5, "R", "Reflection nebula around a red giant"),
 ("NGC 2808", "NGC2808", None, None, 14, "C", "Massive globular in Carina"),
 ("NGC 2442 (Meathook)", "NGC2442", None, None, 6, "G", "Peculiar barred spiral in Volans"),
 ("NGC 2207 + IC 2163", "NGC2207", None, None, 4.3, "G", "Colliding pair in Canis Major"),
 ("Vela Supernova Remnant", None, "08:35:00", "-45:10:00", 480, "E", "Huge HOO field; wide lens or mosaic"),
 ("Pencil Nebula", "NGC2736", None, None, 30, "E", "Vela SNR filament; OIII"),
 ("Eight-Burst Nebula", "NGC3132", None, None, 1.4, "P", "Bright planetary"),
 ("NGC 2818", "NGC2818", None, None, 1.6, "P", "Planetary inside an open cluster"),
 ("NGC 2867", "NGC2867", None, None, 0.3, "P", "Small planetary in Carina"),
 ("NGC 2997", "NGC2997", None, None, 8.9, "G", "Grand-design spiral in Antlia"),
 ("Carina Nebula", "NGC3372", None, None, 120, "E", "Showpiece; the Keyhole region suits long focal lengths"),
 ("Gabriela Mistral Nebula", "NGC3324", None, None, 15, "E", "Next to Carina"),
 ("Southern Pleiades", "IC2602", None, None, 50, "C", "Bright open cluster"),
 ("NGC 3532 (Wishing Well)", "NGC3532", None, None, 55, "C", "Rich open cluster"),
 ("Statue of Liberty Nebula", "NGC3576", None, None, 20, "E", "With NGC 3603"),
 ("Running Chicken Nebula", "IC2944", None, None, 75, "E", "Includes Thackeray's globules"),
 ("NGC 3201", "NGC3201", None, None, 20, "C", "Loose globular in Vela"),
 ("Blue Planetary", "NGC3918", None, None, 0.2, "P", "Tiny; long focal length"),
 ("M45 Pleiades", "Mel22", None, None, 110, "R", "Faint reflection dust around the cluster"),
 ("California Nebula", "NGC1499", None, None, 160, "E", "Large faint Ha nebula"),
 ("Andromeda Galaxy", "NGC224", None, None, 190, "G", "Needs a ~3° field for the whole disc"),
 ("Triangulum Galaxy", "NGC598", None, None, 70, "G", "Large face-on spiral with HII knots"),
 ("Jellyfish Nebula", "IC443", None, None, 50, "E", "Supernova remnant near Eta Geminorum"),
 ("Crab Nebula", "NGC1952", None, None, 7, "E", "Supernova remnant; long focal length"),

 # ---- autumn / winter / spring ----
 ("NGC 1291", "NGC1291", None, None, 11, "G", "Ring-barred lenticular in Eridanus"),
 ("Ghost of Jupiter", "NGC3242", None, None, 0.7, "P", "Bright planetary"),
 ("NGC 2899", "NGC2899", None, None, 1.5, "P", "Bipolar planetary in Vela"),
 ("IC 2448", "IC2448", None, None, 0.2, "P", "Tiny planetary in Carina"),
 ("NGC 3603", "NGC3603", None, None, 4, "E", "Most massive visible HII cluster; next to NGC 3576"),
 ("NGC 3621", "NGC3621", None, None, 9.8, "G", "Bulgeless spiral in Hydra"),
 ("NGC 3923", "NGC3923", None, None, 6.9, "G", "Shell elliptical — deep integration"),
 ("Antennae Galaxies", "NGC4038", None, None, 5.4, "G", "Colliding pair; tidal tails need depth"),
 ("NGC 4372", "NGC4372", None, None, 12, "C", "Globular beside the Dark Doodad"),
 ("Dark Doodad + NGC 4372", None, "12:28:00", "-72:20:00", 180, "R", "Dark nebula strip in Musca"),
 ("Jewel Box", "NGC4755", None, None, 10, "C", "Bright colourful open cluster"),
 ("Coalsack", None, "12:50:00", "-62:30:00", 360, "R", "Dark nebula beside the Cross"),
 ("Sombrero Galaxy", "NGC4594", None, None, 8.5, "G", "Edge-on with dust lane"),
 ("M68", "NGC4590", None, None, 11, "C", "Globular in Hydra"),
 ("NGC 4945", "NGC4945", None, None, 23, "G", "Edge-on spiral in Centaurus"),
 ("NGC 4833", "NGC4833", None, None, 13.5, "C", "Globular in Musca"),
 ("Centaurus A", "NGC5128", None, None, 26, "G", "Dust lane + faint shells"),
 ("Omega Centauri", "NGC5139", None, None, 36, "C", "Biggest globular in the sky"),
 ("NGC 5102", "NGC5102", None, None, 9.7, "G", "Lenticular near Iota Cen"),
 ("Spiral Planetary", "NGC5189", None, None, 2.3, "P", "Inverted-S planetary"),
 ("Southern Pinwheel (M83)", "NGC5236", None, None, 14, "G", "Bright face-on barred spiral"),
 ("NGC 5068", "NGC5068", None, None, 7.5, "G", "Low surface brightness barred spiral"),
 ("NGC 5367 + CG 12", "NGC5367", None, None, 25, "R", "Reflection nebula & cometary globule"),
 ("Rho Ophiuchi complex", "IC4604", None, None, 300, "R", "Colourful dust; wide lens"),
 ("Blue Horsehead", "IC4592", None, None, 60, "R", "Faint reflection nebula in Scorpius"),
 ("M4", "NGC6121", None, None, 26, "C", "Globular next to Antares"),
 ("Dragon's Egg / Rim", "NGC6164", None, None, 6, "E", "Bipolar nebula round an O star; faint halo"),
 ("Fighting Dragons of Ara", "NGC6188", None, None, 60, "E", "SHO favourite"),
 ("Prawn Nebula", "IC4628", None, None, 90, "E", "Big HII region"),
 ("NGC 6231 + Table of Scorpius", "NGC6231", None, None, 60, "C", "Cluster + Sh2-1 region"),
 ("NGC 6215 / 6221 field", "NGC6215", None, None, 2.6, "G", "Galaxy pair in Ara"),
 ("NGC 6300", "NGC6300", None, None, 5.3, "G", "Barred spiral in Ara"),
 ("Bug Nebula", "NGC6302", None, None, 2, "P", "Bipolar planetary"),
 ("Cat's Paw Nebula", "NGC6334", None, None, 50, "E", "Pair with War & Peace"),
 ("War and Peace Nebula", "NGC6357", None, None, 50, "E", "Next to the Cat's Paw"),
 ("NGC 6397", "NGC6397", None, None, 26, "C", "Nearby globular in Ara"),
 ("Pipe & Dark Horse", None, "17:21:00", "-27:00:00", 420, "R", "Dark nebulae; dark site, wide lens"),
 ("Butterfly / Ptolemy (M6, M7)", "NGC6475", None, None, 80, "C", "Two bright open clusters"),
 ("Galactic Centre region", None, "17:45:00", "-29:00:00", 1200, "E", "Wide lens; the Milky Way core"),
 ("Lagoon + Trifid", "NGC6523", None, None, 100, "E", "Both fit together in a ~2° field"),
 ("Trifid Nebula", "NGC6514", None, None, 28, "E", "Emission + reflection; RGB + Ha"),
 ("NGC 6559 region", "NGC6559", None, None, 40, "E", "Faint mixed nebulosity east of the Lagoon"),
 ("Omega / Swan (M17)", "NGC6618", None, None, 40, "E", "Bright HII region"),
 ("Eagle Nebula (M16)", "NGC6611", None, None, 35, "E", "Pillars of Creation at long focal length"),
 ("M22", "NGC6656", None, None, 32, "C", "Bright globular in Sagittarius"),
 ("Corona Australis dust", "NGC6726", None, None, 60, "R", "Reflection + dark nebula with NGC 6723"),
 ("NGC 6744", "NGC6744", None, None, 20, "G", "Milky Way look-alike in Pavo"),
 ("NGC 6752", "NGC6752", None, None, 20, "C", "Third-brightest globular"),
 ("M55", "NGC6809", None, None, 19, "C", "Loose globular in Sagittarius"),
 ("Barnard's Galaxy", "NGC6822", None, None, 17, "G", "Local Group dwarf with HII knots"),
 ("Saturn Nebula", "NGC7009", None, None, 0.7, "P", "Bright planetary"),
 ("M30", "NGC7099", None, None, 12, "C", "Globular in Capricornus"),
 ("IC 5201", "IC5201", None, None, 6.7, "G", "Barred spiral in Grus"),
 ("NGC 7424", "NGC7424", None, None, 9.5, "G", "Face-on barred spiral in Grus"),
 ("Grus Quartet", "NGC7582", None, None, 15, "G", "NGC 7552/7582/7590/7599"),
 ("IC 5332", "IC5332", None, None, 7.8, "G", "Faint face-on spiral in Sculptor"),
 ("Dumbbell Nebula", "NGC6853", None, None, 8, "P", "Bright planetary with faint outer lobes"),
 ("Ring Nebula", "NGC6720", None, None, 1.4, "P", "Small bright planetary; faint outer halo"),
 ("North America Nebula", "NGC7000", None, None, 120, "E", "With the Pelican; ~3° field"),
 ("Veil Nebula", "NGC6960", None, None, 180, "E", "Supernova remnant; ~3° for the whole loop"),

 # ---- northern sky ----
 ("Bode's & Cigar (M81/M82)", "NGC3031", None, None, 60, "G", "Classic pair; M82 shows Ha jets"),
 ("Pinwheel (M101)", "NGC5457", None, None, 29, "G", "Large faint face-on spiral"),
 ("Whirlpool (M51)", "NGC5194", None, None, 11, "G", "Interacting pair with NGC 5195"),
 ("M106", "NGC4258", None, None, 19, "G", "Spiral with anomalous Ha arms"),
 ("Sunflower (M63)", "NGC5055", None, None, 13, "G", "Flocculent spiral with faint stellar stream"),
 ("Black Eye (M64)", "NGC4826", None, None, 10, "G", "Dark dust band across the core"),
 ("Leo Triplet", "NGC3628", None, None, 50, "G", "M65, M66 and NGC 3628 together"),
 ("Markarian's Chain", "NGC4438", None, None, 90, "G", "Virgo Cluster galaxy chain"),
 ("NGC 891", "NGC891", None, None, 13, "G", "Edge-on with a crisp dust lane"),
 ("Needle Galaxy", "NGC4565", None, None, 16, "G", "Thin edge-on spiral"),
 ("Fireworks Galaxy", "NGC6946", None, None, 11, "G", "Face-on spiral; pair with NGC 6939"),
 ("Hercules Cluster (M13)", "NGC6205", None, None, 20, "C", "Showpiece globular"),
 ("M3", "NGC5272", None, None, 18, "C", "Rich globular in Canes Venatici"),
 ("Owl Nebula (M97)", "NGC3587", None, None, 3.4, "P", "Planetary near M108"),
 ("Cat's Eye Nebula", "NGC6543", None, None, 0.4, "P", "Bright compact planetary; faint outer halo"),
 ("Crescent Nebula", "NGC6888", None, None, 20, "E", "Wolf-Rayet shell; HOO"),
 ("Sadr region (IC 1318)", "IC1318", None, None, 120, "E", "Butterfly Nebula in Cygnus"),
 ("Cocoon Nebula", "IC5146", None, None, 12, "E", "Emission/reflection at the end of a dark lane"),
 ("Iris Nebula", "NGC7023", None, None, 18, "R", "Blue reflection nebula in Cepheus"),
 ("Elephant's Trunk (IC 1396)", "IC1396", None, None, 170, "E", "Big HII region; trunk at long focal length"),
 ("Wizard Nebula", "NGC7380", None, None, 25, "E", "Cluster and nebula in Cepheus"),
 ("Bubble Nebula", "NGC7635", None, None, 15, "E", "With M52 in a wider field"),
 ("Pacman Nebula", "NGC281", None, None, 35, "E", "HII region with Bok globules"),
 ("Heart Nebula", "IC1805", None, None, 150, "E", "Pair with the Soul in a ~5° field"),
 ("Soul Nebula", "IC1848", None, None, 150, "E", "Next to the Heart"),
 ("Double Cluster", "NGC869", None, None, 60, "C", "h and Chi Persei"),
 ("Flaming Star Nebula", "IC405", None, None, 50, "E", "With IC 410 (Tadpoles) in ~2°"),
 ("Tadpoles Nebula", "IC410", None, None, 40, "E", "Next to the Flaming Star"),
 ("Monkey Head Nebula", "NGC2174", None, None, 40, "E", "HII region in Orion"),
 ("M35 + NGC 2158", "NGC2168", None, None, 28, "C", "Open cluster pair in Gemini"),
 ("Eskimo Nebula", "NGC2392", None, None, 0.8, "P", "Small bright planetary"),
 ("Hubble's Variable Nebula", "NGC2261", None, None, 3.5, "R", "Small fan-shaped reflection nebula"),
]

def coords(t):
    name, cid, ra, dec, size, kind, note = t
    if cid:
        o = ongc.get(cid)
        return o.ra, o.dec, o.type, (o.constellation or "")
    return ra, dec, {"G": "Galaxy", "E": "Emission nebula", "C": "Star cluster", "R": "Reflection nebula", "P": "Planetary"}[kind], ""

def pick_rig(size, kind):
    """Smallest field that holds the target with margin; next size up as context/alternative."""
    rigs = [r for r in RIGS if r["assign"]] or RIGS
    def fits(r):
        lim = r["max_target"] if r["max_target"] else 0.6 * min(r["fov"])
        return size <= lim
    main = next((r for r in rigs if fits(r)), rigs[-1])
    alt = []
    i = rigs.index(main)
    if not fits(main): alt.append(f"{main['code']} mosaic")
    elif i + 1 < len(rigs): alt.append(f"{rigs[i+1]['code']} (wider)")
    return main["code"], alt

KIND_TXT = {"E": "nb", "P": "nb", "G": "bb", "C": "bb", "R": "bb"}
def filter_text(t):
    r = next(r for r in RIGS if r["code"] == t["rig"])
    if KIND_TXT[t["kind"]] == "nb":
        return "Narrowband" + (f": {r['narrowband']}" if r["narrowband"] else " (Ha/OIII/SII or dual-band)")
    return "Broadband" + (f": {r['broadband']}" if r["broadband"] else " (RGB / LRGB)")


def to_local(d):
    return ephem.Date(d).datetime().replace(tzinfo=dt.timezone.utc).astimezone(ZONE)

def hm(d):
    return to_local(d).strftime("%H:%M")

def new_moon_night(year, month):
    """Local evening date of the first new moon in the month (evening before if it falls before noon)."""
    start = ephem.Date(dt.datetime(year, month, 1, tzinfo=ZONE).astimezone(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(days=1))
    while True:
        nm = ephem.next_new_moon(start)
        loc = to_local(nm)
        night = loc.date() if loc.hour >= 12 else loc.date() - dt.timedelta(days=1)
        if (loc.year, loc.month) == (year, month) or night.month == month:
            return night, loc
        if (loc.year, loc.month) > (year, month):
            return night, loc
        start = ephem.Date(nm + 1)

def _twilight(obs, noon_utc, h, sun):
    obs.date = noon_utc; obs.horizon = h
    try:
        return obs.next_setting(sun, use_center=(h != "-0:34")), obs.next_rising(sun, use_center=(h != "-0:34"))
    except ephem.AlwaysUpError:
        return None
    except ephem.NeverUpError:
        return "never"

def dark_window(obs, noon_utc, sun):
    """Darkest usable window: astronomical, else nautical, else civil, else ±1.5 h around solar midnight."""
    for kind, h in (("astronomical", "-18"), ("nautical", "-12"), ("civil", "-6")):
        r = _twilight(obs, noon_utc, h, sun)
        if r == "never":                      # polar night: dark all day
            return kind, ephem.Date(noon_utc), ephem.Date(noon_utc + 1)
        if r: return kind, r[0], r[1]
    obs.date = noon_utc; mid = obs.next_antitransit(sun)
    return "no real", ephem.Date(mid - 1.5 / 24), ephem.Date(mid + 1.5 / 24)

def hmx(pair, i):
    return hm(pair[i]) if isinstance(pair, tuple) else "—"

def compute(night_date, stars, cat):
    y, m, d = night_date.year, night_date.month, night_date.day
    obs = ephem.Observer(); obs.lat, obs.lon, obs.elevation = LAT, LON, ELEV
    obs.pressure = 0
    noon_utc = ephem.Date(dt.datetime(y, m, d, 12, tzinfo=ZONE).astimezone(dt.timezone.utc).replace(tzinfo=None))
    sun, moon = ephem.Sun(), ephem.Moon()
    ss = _twilight(obs, noon_utc, "-0:34", sun)
    tw = {lbl: _twilight(obs, noon_utc, h, sun) for lbl, h in (("civil", "-6"), ("nautical", "-12"))}
    dark_kind, dusk, dawn = dark_window(obs, noon_utc, sun)
    obs.horizon = "0"
    # moon: altitude sampling through the dark window
    steps = int((dawn - dusk) / ephem.minute / 2) + 1
    times = [ephem.Date(dusk + i * 2 * ephem.minute) for i in range(steps)]
    moon_up = 0
    moon_pos = []
    for tt in times:
        obs.date = tt; moon.compute(obs)
        moon_up += moon.alt > 0
        moon_pos.append((float(moon.ra), float(moon.dec), math.degrees(moon.alt)))
    obs.date = noon_utc
    try: mrise = hm(obs.next_rising(moon))
    except Exception: mrise = "—"
    obs.date = noon_utc
    try: mset = hm(obs.next_setting(moon))
    except Exception: mset = "—"
    moon.compute(ephem.Date((dusk + dawn) / 2))
    night = dict(date=night_date.isoformat(), label=f"{night_date:%a %-d} – {(night_date + dt.timedelta(days=1)):%a %-d %B %Y}",
                 sunset=hmx(ss, 0), sunrise=hmx(ss, 1),
                 civil=(hmx(tw["civil"], 0), hmx(tw["civil"], 1)),
                 nautical=(hmx(tw["nautical"], 0), hmx(tw["nautical"], 1)),
                 astro=(hm(dusk), hm(dawn)), dark_kind=dark_kind, astro_hours=round((dawn - dusk) * 24, 2),
                 tz=to_local(dusk).tzname(),
                 moon_phase=round(moon.phase), moon_up_pct=round(100 * moon_up / len(times)),
                 moonrise=mrise, moonset=mset,
                 moonfree_hours=round((len(times) - moon_up) * 2 / 60, 1))
    out = []
    for t in cat:
        name, cid, _, _, size, kind, note = t
        ra, dec, typ, con = coords(t)
        body = ephem.FixedBody(); body._ra, body._dec, body._epoch = ephem.hours(ra), ephem.degrees(dec), ephem.J2000
        alts, hz = [], []
        for tt in times:
            obs.date = tt; body.compute(obs); alts.append(math.degrees(body.alt)); hz.append(horizon_alt(math.degrees(body.az)))
        maxalt = max(alts)
        thr, flag = HIGH, ""
        if maxalt < HIGH: thr, flag = MID, "*"
        if maxalt < MID: thr, flag = LOW, "**"
        if maxalt < LOW: thr, flag = VLOW, "***"
        raw = [i for i, a in enumerate(alts) if a >= thr]
        widx = [i for i in raw if alts[i] >= hz[i]]
        win = [times[i] for i in widx]
        blocked_spans = []
        for i in raw:
            if alts[i] < hz[i]:
                if blocked_spans and blocked_spans[-1][1] == i - 1: blocked_spans[-1][1] = i
                else: blocked_spans.append([i, i])
        blocked = ", ".join(f"{hm(times[a])}–{hm(times[b])}" for a, b in blocked_spans)
        moon_note = ""
        if widx:
            i = widx[len(widx) // 2]
            mra, mde, malt = moon_pos[i]
            obs.date = times[i]; body.compute(obs)
            msep = math.degrees(float(ephem.separation((mra, mde), (float(body.ra), float(body.dec)))))
            up_frac = sum(moon_pos[j][2] > 0 for j in widx) / len(widx)
            if up_frac > 0 and night["moon_phase"] >= 10:
                moon_note = f"Moon {night['moon_phase']}% up {round(up_frac*100)}% of window, {msep:.0f}° away"
        mid = ephem.Date((dusk + dawn) / 2)
        obs.date = ephem.Date(mid - 0.5)
        tr = obs.next_transit(body); obs.date = tr; body.compute(obs)
        bra, bde = float(body.a_ra), float(body.a_dec)
        cs = min(stars, key=lambda s: sep(bra, bde, s[1], s[2]) if s[3] <= 4.0 else 999)
        best_possible = 90 - abs(float(ephem.degrees(dec)) * 180 / math.pi - float(ephem.degrees(LAT)) * 180 / math.pi)
        rmain, ralt = pick_rig(size, kind)
        out.append(dict(
            blocked=blocked, raw_hours=round(len(raw) * 2 / 60, 1),
            ra_deg=math.degrees(float(ephem.hours(ra))), dec_deg=math.degrees(float(ephem.degrees(dec))), moon=moon_note,
            name=name, cat=cid or "", ra=str(ra)[:8], dec=str(dec)[:9], type=typ, con=con, size=size, kind=kind,
            note=note, rig=rmain, rig_alt=ralt, filters=None,
            win=(hm(win[0]), hm(win[-1])) if win else None, win_start=float(win[0]) if win else None, win_end=float(win[-1]) if win else None,
            win_hours=round(len(win) * 2 / 60, 1), thr=thr, flag=flag,
            transit=hm(tr), transit_alt=round(math.degrees(body.alt)), transit_in_dark=dusk <= tr <= dawn,
            max_alt_dark=round(maxalt), never=best_possible < VLOW, low_all_year=best_possible < LOW,
            star=f"{cs[0]} (mag {cs[3]}, {sep(bra, bde, cs[1], cs[2]):.1f}°)",
            sortkey=float(win[0] + win[-1]) / 2 if win else 9e9,
        ))
        out[-1]["filters"] = filter_text(out[-1])
    out.sort(key=lambda x: x["sortkey"])
    tol = 10 * ephem.minute
    for t in out:
        if t["flag"] == "***" and not t["low_all_year"]:
            t["group"] = "off"; continue          # southern target at low culmination: out of season
        if not t["win"] or t["win_hours"] < 0.75:
            t["group"] = ("never" if t["never"] else
                          "hidden" if t["raw_hours"] >= 0.75 else "off")
            continue
        if t["flag"] == "***":
            t["group"] = "low"; continue
        at_dusk = t["win_start"] - float(dusk) <= tol
        at_dawn = float(dawn) - t["win_end"] <= tol
        t["group"] = "all" if at_dusk and at_dawn else "evening" if at_dusk else "morning" if at_dawn else "midnight"
    return night, out

def prospects(targets):
    """Automatic picks: per rig, longest high window, nebulae/galaxies before clusters."""
    pref = {"E": 3, "P": 2, "G": 3, "R": 2, "C": 1}
    picks = []
    for code, n in ((r["code"], r["picks"]) for r in RIGS):
        cands = [t for t in targets if t["rig"] == code and t["group"] in ("all", "evening", "midnight", "morning")]
        cands.sort(key=lambda t: (-(t["win_hours"] * pref[t["kind"]] + t["max_alt_dark"] / 30)))
        picks += [(code, t) for t in cands[:n]]
    return picks

# ---------------- rendering ----------------
GROUPS = [("all", "All night", "Above the threshold for the whole dark window."),
          ("evening", "Evening — catch early", "Already up at dusk and sinking; start with these."),
          ("midnight", "Middle of the night", "Rise above the threshold after dusk and drop below it before dawn."),
          ("morning", "Morning risers", "Climbing towards dawn; best in a pre-dawn session or next month.")]

def fmt_size(s): return f"{s/60:.1f}°" if s >= 90 else f"{s:g}′"
def fwin(t): return f"{t['win'][0]}–{t['win'][1]} ({t['win_hours']} h){' ' + t['flag'] if t['flag'] else ''}"
def ftr(t): return f"{t['transit']} @ {t['transit_alt']}°" + ("" if t["transit_in_dark"] else f" (outside darkness; best in dark {t['max_alt_dark']}°)")
def frig(t): return t["rig"] + (f" (alt: {', '.join(t['rig_alt'])})" if t["rig_alt"] else "")
def fname(t):
    extra = t["cat"] and t["cat"].replace(" ", "") not in t["name"].replace(" ", "")
    return t["name"] + (f" ({t['cat']})" if extra else "")

COLS = ["Done", "Object", "Type · size · con", "RA / Dec (J2000)", "Rig", "Imaging window", "Transit", "Close star", "Notes"]
def row(t):
    return ["☐", fname(t), f"{t['type']} · {fmt_size(t['size'])}" + (f" · {t['con']}" if t["con"] else ""),
            f"{t['ra']} / {t['dec']}", frig(t), fwin(t), ftr(t), t["star"], t["note"]]

def sections(night, rigs, targets):
    """Yield (kind, payload) blocks shared by the HTML and Markdown renderers."""
    R = {r["code"]: r for r in rigs}
    n = night
    yield "h1", f"Prospective Imaging Objects — {SITES[SITE]['title']}, {n['label']}"
    moon = ("no moon during darkness" if n["moon_up_pct"] == 0 else
            f"moon {n['moon_phase']}% lit, up for {n['moon_up_pct']}% of the dark window")
    yield "p", (f"{n['dark_kind'].capitalize()} darkness {n['astro'][0]}–{n['astro'][1]} {n['tz']} "
                f"({int(n['astro_hours'])} h {round(n['astro_hours'] % 1 * 60)} min); {moon}.")
    yield "h2", "The night"
    yield "table", (["", n["tz"]], [
        ["Sunset / sunrise", f"{n['sunset']} / {n['sunrise']}"],
        ["Civil dusk / dawn (−6°)", f"{n['civil'][0]} / {n['civil'][1]}"],
        ["Nautical dusk / dawn (−12°)", f"{n['nautical'][0]} / {n['nautical'][1]}"],
        [f"{n['dark_kind'].capitalize()} dark: start / end", f"{n['astro'][0]} / {n['astro'][1]}"],
        ["Moon", moon]])
    yield "h2", "Rigs"
    yield "table", (["Rig", "Setup", "Focal length", "Field of view", "Image scale"],
        [[r["code"], r["name"], f"{r['fl']} mm",
          (f"{r['fov'][0]/60:.2f}° × {r['fov'][1]/60:.2f}°" if r["fov"][0] > 90 else f"{r['fov'][0]}′ × {r['fov'][1]}′"),
          f"{r['scale']}″/px"] for r in rigs])
    yield "p", ("Each target gets the smallest field that holds it. Windows are time above the threshold during darkness (astronomical where it exists); "
                "objects that never reach 45° use 30° (*), 25° (**) or 15° (***). Everything shifts ~4 min earlier per night.")
    picks = prospects(targets)
    yield "h2", "Primary prospects (automatic)"
    yield "table", (["Rig", "Target", "Window", "Best altitude"],
                    [[c, fname(t), fwin(t), f"{t['max_alt_dark']}°"] for c, t in picks])
    for key, title, blurb in GROUPS:
        ts = [t for t in targets if t["group"] == key]
        if not ts: continue
        yield "h2", title
        yield "p", blurb
        yield "table", (COLS, [row(t) for t in ts])
    yield "h2", "Summary by rig"
    for code in (r["code"] for r in RIGS):
        ts = sorted([t for t in targets if t["rig"] == code and t["group"] in ("all", "evening", "midnight", "morning")], key=lambda t: -t["win_hours"])
        yield "p", f"**Rig {code} — {R[code]['name']}:** " + ", ".join(f"{t['name']} ({t['win_hours']} h)" for t in ts)
    low = [t for t in targets if t["group"] == "low"]
    if low:
        yield "h2", f"Low all year (peak under {LOW}°)"
        yield "p", (f"Imageable, but through 2.5–3.5 airmasses: softer stars and more extinction. "
                    f"Windows here use a {VLOW}° threshold (***). Short subs and a clear low horizon help.")
        yield "table", (COLS, [row(t) for t in low])
    off = [t for t in targets if t["group"] == "off"]
    if off:
        yield "h2", "Out of season this month"
        yield "p", ", ".join(t["name"] for t in off)
    never = [t for t in targets if t["group"] == "never"]
    if never:
        yield "h2", f"Below {VLOW}° all year from {lat_label()}"
        yield "p", ", ".join(t["name"] for t in never)

def esc(x): return html.escape(str(x))
def md_inline_html(x):
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", esc(x))

# ---------------- thumbnails ----------------
# DSS2 colour (or Mellinger for very wide fields) cut out at the assigned rig's field of view,
# from the CDS hips2fits service. Cached on disk and embedded, so the HTML works offline (e.g. at a dark site).
CACHE = (os.path.expanduser("~/Library/Caches/nightplan") if sys.platform == "darwin" else
         os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "nightplan", "cache") if os.name == "nt" else
         os.path.expanduser("~/.cache/nightplan"))
HIPS_URL = "https://alasky.cds.unistra.fr/hips-image-services/hips2fits"

def thumb_spec(t):
    r = next(r for r in RIGS if r["code"] == t["rig"])
    fx, fy = r["fov"][0] / 60, r["fov"][1] / 60              # degrees
    w = THUMB_W; h = max(120, round(w * fy / fx))
    survey = "CDS/P/DSS2/color" if fx <= 4 else "CDS/P/Mellinger/color"
    q = urllib.parse.urlencode(dict(hips=survey, width=w, height=h, fov=round(fx, 4), projection="TAN",
                                    coordsys="icrs", ra=round(t["ra_deg"], 5), dec=round(t["dec_deg"], 5), format="jpg",
                                    **({"stretch": "sqrt"} if survey.endswith("DSS2/color") else {})))
    return f"{HIPS_URL}?{q}", fx, fy, w, h

def aladin_link(t, fov):
    return ("https://aladin.cds.unistra.fr/AladinLite/?" +
            urllib.parse.urlencode(dict(target=f"{t['ra_deg']:.5f} {t['dec_deg']:.5f}", fov=round(fov * 1.5, 3), survey="CDS/P/DSS2/color")))

def _ssl_context():
    """Use certifi's CA bundle when available (python.org builds on macOS often lack system certificates)."""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()

THUMB_ERRORS = []

def fetch_thumbs(targets, embed=True, workers=6):
    """Return {name: src}; src is a data: URI when cached/downloaded, else the remote URL."""
    os.makedirs(CACHE, exist_ok=True)
    ctx = _ssl_context()
    def one(t):
        url = thumb_spec(t)[0]
        path = os.path.join(CACHE, hashlib.sha1(url.encode()).hexdigest()[:16] + ".jpg")
        if not embed: return t["name"], url
        if not os.path.exists(path):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "nightplan/1.0"})
                with urllib.request.urlopen(req, timeout=45, context=ctx) as resp:
                    data = resp.read()
                if data[:2] != b"\xff\xd8": raise ValueError("server did not return a JPEG")
                open(path, "wb").write(data)
            except Exception as e:
                THUMB_ERRORS.append(f"{type(e).__name__}: {e}")
                return t["name"], url
        return t["name"], "data:image/jpeg;base64," + base64.b64encode(open(path, "rb").read()).decode()
    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        return dict(ex.map(one, targets))

# ---------------- HTML ----------------
CSS = """
:root{color-scheme:light dark;--bg:light-dark(#fbfbfa,#0d1117);--card:light-dark(#fff,#161b22);--ink:light-dark(#1d1d1f,#e6e6e6);
--mute:light-dark(#6b6b70,#9aa0a6);--line:light-dark(#e3e3e3,#2b313a);--acc:light-dark(#b3261e,#ff7b72)}
*{box-sizing:border-box}body{margin:0 auto;max-width:1400px;padding:24px 20px 60px;background:var(--bg);color:var(--ink);
font:14px/1.45 -apple-system,BlinkMacSystemFont,"Helvetica Neue",Arial,sans-serif}
h1{font-size:28px;line-height:1.1;margin:0 0 6px}h2{font-size:19px;margin:34px 0 4px;padding-bottom:4px;border-bottom:1px solid var(--line)}
.lede{font-size:16px;margin:0 0 14px}.mute{color:var(--mute)}
table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}th,td{border-bottom:1px solid var(--line);padding:5px 7px;text-align:left;vertical-align:top}
th{font-weight:600;color:var(--mute)}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:14px;margin-top:10px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden;display:flex;flex-direction:column}
.card.done{opacity:.45}
.ph{position:relative;background:#000;aspect-ratio:var(--ar)}.ph img{display:block;width:100%;height:100%;object-fit:cover}
.ph .fov{position:absolute;left:6px;bottom:5px;font-size:11px;color:#fff;text-shadow:0 0 3px #000}
.ph .nothumb{color:#999;font-size:12px;padding:20px;text-align:center}
.body{padding:9px 11px 11px}.ttl{display:flex;justify-content:space-between;gap:8px;align-items:baseline}
.ttl b{font-size:15px}.rig{font-weight:700;color:var(--acc);white-space:nowrap}
dl{display:grid;grid-template-columns:auto 1fr;gap:2px 10px;margin:6px 0 0;font-size:12.5px}dt{color:var(--mute)}dd{margin:0}
.moon{color:var(--acc)}label.tick{font-size:12px;color:var(--mute);cursor:pointer;user-select:none}
a{color:inherit}
@media print{body{max-width:none;padding:0}.card{break-inside:avoid}h2{break-after:avoid}}
"""

JS = """
(function(){var k='nightplan-done';var s={};try{s=JSON.parse(localStorage.getItem(k)||'{}')}catch(e){}
document.querySelectorAll('.card').forEach(function(c){var n=c.dataset.n,b=c.querySelector('input');
if(s[n]){b.checked=true;c.classList.add('done')}
b.addEventListener('change',function(){s[n]=b.checked;c.classList.toggle('done',b.checked);try{localStorage.setItem(k,JSON.stringify(s))}catch(e){}})})})();
"""

def card(t, src):
    url, fx, fy, w, h = thumb_spec(t)
    fov_txt = (f"{fx:.1f}° × {fy:.1f}°" if fx >= 1 else f"{fx*60:.0f}′ × {fy*60:.0f}′") + f" — rig {t['rig']} field"
    img = (f'<a href="{esc(aladin_link(t, fx))}" title="Open in Aladin Lite"><img loading="lazy" src="{esc(src)}" alt="{esc(t["name"])}"></a>'
           if src else '<div class="nothumb">no image</div>')
    rows = [("Type", f"{t['type']} · {fmt_size(t['size'])}" + (f" · {t['con']}" if t["con"] else "")),
            ("RA / Dec", f"{t['ra']} / {t['dec']}"),
            ("Window", fwin(t)), ("Transit", ftr(t)), ("Close star", t["star"]),
            ("Rig", frig(t)), ("Filters", t["filters"]), ("Notes", t["note"])]
    moon = f'<dt>Moon</dt><dd class="moon">{esc(t["moon"])}</dd>' if t.get("moon") else ""
    if t.get("blocked"): moon += f'<dt>Horizon</dt><dd class="moon">Behind your horizon {esc(t["blocked"])}</dd>'
    return (f'<div class="card" data-n="{esc(t["name"])}"><div class="ph" style="--ar:{w}/{h}">{img}<span class="fov">{esc(fov_txt)}</span></div>'
            f'<div class="body"><div class="ttl"><b>{esc(fname(t))}</b><span class="rig">{esc(t["rig"])}</span></div>'
            f'<dl>{"".join(f"<dt>{esc(a)}</dt><dd>{esc(b)}</dd>" for a, b in rows)}{moon}</dl>'
            f'<label class="tick"><input type="checkbox"> imaged</label></div></div>')

def table_html(head, rows):
    return ("<table><thead><tr>" + "".join(f"<th>{esc(h)}</th>" for h in head) + "</tr></thead><tbody>" +
            "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in r) + "</tr>" for r in rows) + "</tbody></table>")

def render_html(night, rigs, targets, thumbs):
    n = night
    moon = ("No moon during darkness" if n["moon_up_pct"] == 0 else
            f"Moon {n['moon_phase']}% lit, up for {n['moon_up_pct']}% of darkness ({n['moonfree_hours']} h moon-free)")
    hz_txt = (f"Horizon: {len(HORIZON_FILES)} file(s) merged, highest wins ({', '.join(HORIZON_FILES)})." if HORIZON_FILES
              else "Horizon: none loaded, flat horizon assumed.")
    P = [f"<h1>Prospective imaging objects — {esc(SITES[SITE]['title'])}, {esc(n['label'])}</h1>",
         (f"<p class='lede'><b>No astronomical darkness tonight</b> at this latitude; using {esc(n['dark_kind'])} twilight instead. " if n['dark_kind'] != 'astronomical' else "<p class='lede'>") + f"{esc(n['dark_kind'].capitalize())} darkness <b>{n['astro'][0]}–{n['astro'][1]} {n['tz']}</b> "
         f"({int(n['astro_hours'])} h {round(n['astro_hours'] % 1 * 60)} min). {esc(moon)}.</p>",
         f"<p class='mute'>{esc(hz_txt)} Windows only count time a target is above both the altitude threshold and your horizon.</p>",
         table_html(["Sunset", "Civil dusk", "Nautical dusk", "Dark from", "Dark until", "Nautical dawn", "Sunrise", "Moonrise", "Moonset"],
                    [[n["sunset"], n["civil"][0], n["nautical"][0], n["astro"][0], n["astro"][1], n["nautical"][1], n["sunrise"], n["moonrise"], n["moonset"]]]),
         "<h2>Rigs</h2>",
         table_html(["Rig", "Setup", "Focal length", "Field of view", "Image scale"],
                    [[r["code"], r["name"], f"{r['fl']} mm",
                      (f"{r['fov'][0]/60:.2f}° × {r['fov'][1]/60:.2f}°" if r["fov"][0] > 90 else f"{r['fov'][0]}′ × {r['fov'][1]}′"),
                      f"{r['scale']}″/px"] for r in rigs]),
         f"<p class='mute'>Each target gets the smallest rig field that holds it. Windows: time ≥{HIGH}° during darkness (astronomical where it exists, else nautical or civil — see the header) and above your horizon; objects that never reach {HIGH}° "
         f"use {MID}° (*), {LOW}° (**) or {VLOW}° (***). Thumbnails show the assigned rig's field, north up (DSS2 colour; Mellinger for wide fields; "
         "via CDS hips2fits). Click one to open Aladin Lite. Ticks are remembered in this browser.</p>",
         "<h2>Primary prospects (automatic)</h2>",
         table_html(["Rig", "Target", "Window", "Best altitude", "Moon"],
                    [[c, fname(t), fwin(t), f"{t['max_alt_dark']}°", t.get("moon") or "—"] for c, t in prospects(targets)])]
    for key, title, blurb in GROUPS + [("low", f"Low all year (peak under {LOW}°)",
                                        "Imageable through 2.5–3.5 airmasses: short subs and a clear low horizon.")]:
        ts = [t for t in targets if t["group"] == key]
        if not ts: continue
        P += [f"<h2>{esc(title)}</h2>", f"<p class='mute'>{esc(blurb)}</p>",
              "<div class='cards'>" + "".join(card(t, thumbs.get(t["name"])) for t in ts) + "</div>"]
    P.append("<h2>Summary by rig</h2>")
    for code in (r["code"] for r in RIGS):
        ts = sorted([t for t in targets if t["rig"] == code and t["group"] in ("all", "evening", "midnight", "morning")], key=lambda t: -t["win_hours"])
        P.append(f"<p><b>Rig {code}:</b> " + esc(", ".join(f"{t['name']} ({t['win_hours']} h)" for t in ts)) + "</p>")
    hid = [t for t in targets if t["group"] == "hidden"]
    if hid: P += ["<h2>Hidden by your horizon tonight</h2>",
                  "<p class='mute'>" + esc(', '.join(t['name'] + ' (peaks ' + str(t['max_alt_dark']) + '°)' for t in hid)) + "</p>"]
    off = [t["name"] for t in targets if t["group"] == "off"]
    if off: P += ["<h2>Out of season tonight</h2>", f"<p class='mute'>{esc(', '.join(off))}</p>"]
    nev = [t["name"] for t in targets if t["group"] == "never"]
    if nev: P += [f"<h2>Below {VLOW}° all year from {lat_label()}</h2>", f"<p class='mute'>{esc(', '.join(nev))}</p>"]
    P.append("<p class='mute'>Images: DSS2 / Mellinger via CDS HiPS2FITS (alasky.cds.unistra.fr). Positions: OpenNGC. Ephemerides: PyEphem.</p>")
    return (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{esc(SITES[SITE]['title'])} plan {n['date']}</title><style>{CSS}</style></head><body>{''.join(P)}<script>{JS}</script></body></html>")

def render_md(night, rigs, targets):
    out = []
    for kind, p in sections(night, rigs, targets):
        if kind == "h1": out.append(f"# {p}")
        elif kind == "h2": out.append(f"## {p}")
        elif kind == "p": out.append(p)
        else:
            head, rows = p
            out.append("| " + " | ".join(head) + " |\n|" + "---|" * len(head) + "\n" +
                       "\n".join("| " + " | ".join(str(c).replace("|", "/") for c in r) + " |" for r in rows))
    return "\n\n".join(out) + "\n"

# ---------------- outlook ----------------
def outlook(days):
    """Darkness and moon for the next N nights, to pick a promising one."""
    obs = ephem.Observer(); obs.lat, obs.lon, obs.elevation, obs.pressure = LAT, LON, ELEV, 0
    sun, moon = ephem.Sun(), ephem.Moon()
    today = tonight_date()
    print(f"{'Night':<16}{'Dark':<14}{'Dark h':>7}{'Moon %':>8}{'Moon-free h':>13}")
    for k in range(days):
        d = today + dt.timedelta(days=k)
        noon = ephem.Date(dt.datetime(d.year, d.month, d.day, 12, tzinfo=ZONE).astimezone(dt.timezone.utc).replace(tzinfo=None))
        kind, dusk, dawn = dark_window(obs, noon, sun)
        n = int((dawn - dusk) / ephem.minute / 5) + 1; free = 0
        obs.horizon = "0"
        for i in range(n):
            obs.date = ephem.Date(dusk + i * 5 * ephem.minute); moon.compute(obs); free += moon.alt < 0
        moon.compute(ephem.Date((dusk + dawn) / 2))
        bar = "█" * round(free * 5 / 60)
        print(f"{d:%a %d %b}     {hm(dusk)}–{hm(dawn)}   {(dawn-dusk)*24:6.1f}{moon.phase:8.0f}{free*5/60:13.1f}  {bar}")

def tonight_date():
    now = dt.datetime.now(ZONE)
    return (now - dt.timedelta(days=1)).date() if now.hour < 9 else now.date()

def run(night_date, stars, args, label=None):
    night, targets = compute(night_date, stars, T)
    stem = os.path.join(args.out, f"{re.sub(r'[^A-Za-z0-9]+', '-', SITE)}_plan_{label or night_date.strftime('%Y-%m-%d')}")
    shown = [t for t in targets if t["group"] not in ("off", "never")]
    thumbs = {} if args.no_thumbs else fetch_thumbs(shown, embed=not args.link_thumbs)
    open(stem + ".html", "w").write(render_html(night, RIGS, targets, thumbs))
    json.dump(dict(night=night, rigs=RIGS, targets=targets), open(stem + ".json", "w"), indent=1)
    if args.md: open(stem + ".md", "w").write(render_md(night, RIGS, targets))
    got = sum(v.startswith("data:") for v in thumbs.values())
    print(f"{stem}.html — {night['label']}, dark {night['astro'][0]}–{night['astro'][1]} {night['tz']} "
          f"({night['astro_hours']} h), moon {night['moon_phase']}%, {len(shown)} targets"
          + ("" if args.no_thumbs or args.link_thumbs else f", {got}/{len(shown)} thumbnails embedded"))
    if THUMB_ERRORS:
        print(f"  thumbnail downloads failed ({len(THUMB_ERRORS)}); first error: {THUMB_ERRORS[0]}")
        if "CERTIFICATE" in THUMB_ERRORS[0].upper():
            print("  fix: install certifi into the script's Python (pip install certifi) and run again")
        print("  the page links the images instead, so they still show when you're online")
        THUMB_ERRORS.clear()
    return stem + ".html"

def init_config(path):
    if os.path.exists(path): sys.exit(f"{path} already exists; edit it, or delete it first")
    src = os.path.join(HERE, "config.example.toml")
    open(path, "w").write(open(src).read())
    print(f"Wrote {path}. Edit your site(s) and rig(s), then run:  python3 nightplan.py")

if __name__ == "__main__":
    import argparse, webbrowser
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("when", nargs="?", default="tonight",
                    help="tonight (default), tomorrow, YYYY-MM-DD, YYYY-MM (that month's new moon), YYYY (all 12), outlook, or init")
    ap.add_argument("days", nargs="?", type=int, default=30, help="for outlook: number of nights (default 30)")
    ap.add_argument("--config", help="path to config.toml (default: ./config.toml, next to the script, or ~/.config/nightplan/)")
    ap.add_argument("--site", help="site key from config.toml (default: the one marked default)")
    ap.add_argument("--horizon", action="append", default=[], help="extra .hrz file to merge for this run (repeatable)")
    ap.add_argument("--md", action="store_true", help="also write Markdown")
    ap.add_argument("--out", help="output folder (default: [output] folder in config, else ./plans)")
    ap.add_argument("--no-open", action="store_true", help="don't open the page when done")
    ap.add_argument("--no-thumbs", action="store_true", help="skip thumbnails")
    ap.add_argument("--link-thumbs", action="store_true", help="link thumbnails instead of embedding (smaller file, needs internet to view)")
    a = ap.parse_args()
    if a.when == "init":
        init_config(a.config or "config.toml"); sys.exit()
    load_config(a.config)
    set_site(a.site or default_site(), a.horizon)
    if a.when == "outlook":
        outlook(a.days); sys.exit()
    a.out = a.out or CFG.get("output", {}).get("folder", "plans")
    os.makedirs(a.out, exist_ok=True)
    stars = star_list()
    parts = a.when.split("-")
    if a.when not in ("tonight", "tomorrow") and not (1 <= len(parts) <= 3 and all(x.isdigit() for x in parts)):
        sys.exit(f"Didn't understand {a.when!r}: use tonight, tomorrow, YYYY-MM-DD, YYYY-MM, YYYY, outlook or init")
    if a.when == "tonight": pages = [run(tonight_date(), stars, a)]
    elif a.when == "tomorrow": pages = [run(tonight_date() + dt.timedelta(days=1), stars, a)]
    elif len(parts) == 3: pages = [run(dt.date(*map(int, parts)), stars, a)]
    elif len(parts) == 2:
        y, m = int(parts[0]), int(parts[1])
        pages = [run(new_moon_night(y, m)[0], stars, a, f"{y}-{m:02d}")]
    else:
        y = int(parts[0])
        pages = [run(new_moon_night(y, m)[0], stars, a, f"{y}-{m:02d}") for m in range(1, 13)]
    if len(pages) == 1 and not a.no_open:
        webbrowser.open("file://" + os.path.abspath(pages[0]))
