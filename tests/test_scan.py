from app.scanner import slug_from_input


def test_slugs():
    assert slug_from_input("dj", "Noir & Haze") == "noir-&-haze"
    assert slug_from_input("dj", "Hernán Cattáneo") == "hernan-cattaneo"
    assert slug_from_input("dj", "https://www.1001tracklists.com/artist/eric-prydz/tracklists.html") == "eric-prydz"
    assert slug_from_input("dj", "https://www.1001tracklists.com/dj/anyma/index.html") == "anyma"
