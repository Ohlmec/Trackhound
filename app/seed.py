"""Starter watchlist, loaded once into an empty database (SEED_WATCHLIST=0 skips it).

It's only a starting point: remove what you don't want on the Watchlist page.

DJ slugs marked (guess) weren't checked against 1001Tracklists. If an entry shows
"0 listed" after the first scan, MixesDB probably files it under another name:
fix it in that row's MixesDB box on the Watchlist page.
"""

GENRES = [
    # (1001Tracklists slug, display name). All have a MixesDB category.
    ("house", "House"),
    ("techno", "Techno"),
    ("tech-house", "Tech House"),
    ("progressive-house", "Progressive House"),
]

DJS = [
    # DJ Mag Top 100 2025, top 10
    ("david-guetta", "David Guetta"),          # guess
    ("martin-garrix", "Martin Garrix"),        # guess
    ("alok", "Alok"),                          # guess
    ("dimitri-vegas-&-like-mike", "Dimitri Vegas & Like Mike"),  # guess
    ("armin-van-buuren", "Armin van Buuren"),  # guess
    ("timmy-trumpet", "Timmy Trumpet"),        # guess
    ("fisher", "FISHER"),                      # guess
    ("afrojack", "Afrojack"),                  # guess
    ("charlotte-de-witte", "Charlotte de Witte"),  # guess
    ("anyma", "Anyma"),                        # checked 2026-12-20
]

# Where MixesDB files a DJ under a different name (checked 2026-12-20).
MIXESDB_NAMES = {
    "dimitri-vegas-&-like-mike": "Dimitri Vegas, Like Mike",
    "hernan-cattaneo": "Hernan Cattaneo",
}

# Every genre listed on 1001Tracklists (Dec 2026), for the add-genre dropdown.
ALL_GENRES = [
    ("afro-house", "Afro House"), ("amapiano", "Amapiano"), ("bass-house", "Bass House"),
    ("bassline-garage-grime", "Bassline / Garage / Grime"), ("breaks", "Breaks"),
    ("chicago-house-detroit-sound", "Chicago House / Detroit Sound"),
    ("dance-electro-pop", "Dance / Electro Pop"), ("deep-house", "Deep House"),
    ("drum-n-bass", "Drum & Bass"), ("dubstep", "Dubstep"), ("electro", "Electro"),
    ("electronica", "Electronica"), ("funky-groove-house", "Funky / Groove House"),
    ("goa-psy-trance", "Goa / Psy-Trance"), ("hard-dance", "Hard Dance"), ("house", "House"),
    ("indie-dance", "Indie Dance"), ("jackin'-house", "Jackin' House"), ("mainstage", "Mainstage"),
    ("melodic-house-techno", "Melodic House/Techno"), ("minimal-deeptech", "Minimal / Deep Tech"),
    ("nu-disco-disco", "Nu Disco / Disco"), ("organic-house-downtempo", "Organic House / Downtempo"),
    ("progressive-house", "Progressive House"), ("tech-house", "Tech House"), ("techno", "Techno"),
    ("trance", "Trance"), ("tribal-house", "Tribal House"),
]


def seed(db) -> None:
    from .mixesdb import GENRE_MAP

    if db.watchlist():
        return
    for slug, name in GENRES:
        db.add_watch("genre", slug, name, mixesdb=GENRE_MAP.get(slug))
    for slug, name in DJS:
        db.add_watch("dj", slug, name, mixesdb=MIXESDB_NAMES.get(slug, name))
