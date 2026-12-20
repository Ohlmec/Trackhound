from app.djnames import dj_for, split_title


def test_split_title():
    assert split_title("Anyma @ Afterlife, Tulum 2026-12-14") == ("Anyma", "Afterlife, Tulum 2026-12-14")
    assert split_title("L3ni - Glitterbox Radio Show 493") == ("L3ni", "Glitterbox Radio Show 493")
    assert split_title("Tale Of Us & Anyma @ Kappa FuturFestival") == ("Tale Of Us & Anyma", "Kappa FuturFestival")
    assert split_title("Essential Mix") == ("", "Essential Mix")


def test_dj_for():
    # b2b: title names both, keep both
    assert dj_for("Tale Of Us & Anyma @ Kappa", "dj:Anyma") == ("Tale Of Us & Anyma", "Kappa")
    # MixesDB DJ entry with accents vs plain title
    assert dj_for("Hernan Cattaneo - Resident 700", "dj:Hernán Cattáneo (MixesDB)") == ("Hernan Cattaneo", "Resident 700")
    # Title doesn't lead with the DJ: show watchlist DJ, keep whole title
    assert dj_for("BBC Radio 1 Essential Mix", "dj:Eric Prydz") == ("Eric Prydz", "BBC Radio 1 Essential Mix")
    # Genre-found sets: parse the title
    assert dj_for("Folamour - Live at Glastonbury", "genre:Disco House") == ("Folamour", "Live at Glastonbury")
    assert dj_for("Some Radio Show 12", "sent from browser") == ("", "Some Radio Show 12")
