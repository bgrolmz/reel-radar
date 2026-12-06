from reel_radar.notes import apply_note, parse_note
from reel_radar.profile import load_sections, profile_for_extraction
from reel_radar.schema import Category, ReelAnalysis, UserList


def test_gift_with_person_and_free_text():
    c = parse_note("#hediye deniz çok tatlı bu")
    assert c.lists == [UserList.gift] and c.person == "Deniz" and c.free_text == "çok tatlı bu"


def test_turkish_spelling_variants_and_category_tags():
    c = parse_note("#Alınacak #BORSA #İçerik hisse botuna eklenir mi?")
    assert c.lists == [UserList.to_buy]
    assert c.category is Category.content_creation  # last category tag wins
    assert c.free_text == "hisse botuna eklenir mi?"


def test_unknown_hashtag_stays_in_text_and_empty_note():
    assert parse_note("#yaz2026 güzel").free_text == "#yaz2026 güzel"
    c = parse_note(None)
    assert c.lists == [] and c.category is None and c.free_text == ""


def test_apply_note_overrides_category_and_merges_lists():
    r = ReelAnalysis(category=Category.shopping, title="T", summary="S", lists=[UserList.to_try])
    apply_note(r, parse_note("#hediye deniz #urun"))
    assert r.category is Category.shopping
    assert r.lists == [UserList.to_try, UserList.gift] and r.person == "Deniz"
    assert r.user_note == "#hediye deniz #urun"


PROFILE = """# Profil
<!-- comment -->
## Genel
- AI fan

## Kişiler
- Deniz: yıldız, mor

## Konum
- Ataşehir
"""


def test_profile_sections_and_privacy(tmp_path):
    f = tmp_path / "profile.md"
    f.write_text(PROFILE, encoding="utf-8")
    s = load_sections(f)
    assert set(s) == {"Genel", "Kişiler", "Konum"}

    plain = profile_for_extraction(s, parse_note("güzel araç"))
    assert "AI fan" in plain and "Deniz" not in plain and "Ataşehir" not in plain

    gift = profile_for_extraction(s, parse_note("#hediye deniz"))
    assert "Deniz" in gift and "Ataşehir" not in gift            # people only when asked, location never

    named = profile_for_extraction(s, parse_note("bunu DENİZ'e alalım"))
    assert "yıldız" in named


def test_missing_profile_is_empty(tmp_path):
    assert load_sections(tmp_path / "nope.md") == {}
