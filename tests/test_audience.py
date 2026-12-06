from reel_radar.audience import OWNER, SHARED, audiences, display_name


def test_owner_and_friend_labels():
    assert audiences("ben") == [OWNER]
    assert audiences("deniz") == ["Deniz"]
    assert display_name("ilker") == "İlker"


def test_friend_note_naming_bugra_also_goes_to_owner():
    assert audiences("ali", "Buğraya not: bunu dene") == ["Ali", OWNER]
    assert audiences("ali", "bugra bak buna") == ["Ali", OWNER]
    assert audiences("ali", "çok iyi") == ["Ali"]


def test_together_goes_to_shared_list():
    assert audiences("deniz", "bunu beraber izleriz") == ["Deniz", OWNER, SHARED]
    assert audiences("deniz", "Birlikte bakalım mı") == ["Deniz", OWNER, SHARED]
    assert audiences("ben", "#birlikte") == [OWNER, SHARED]
    assert audiences("deniz", "beraberlik çok güzel") == ["Deniz"]  # not a plan to do it together


def test_other_friends_together_never_reaches_denizs_page():
    assert audiences("ali", "beraber izleriz") == ["Ali"]
    assert audiences("ali", "buğra beraber izleriz") == ["Ali", OWNER]
