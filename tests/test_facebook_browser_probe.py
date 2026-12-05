"""Test visible-link verification without needing a browser or credentials."""
from scripts.facebook_browser_probe import matching_photos, post_key


URL = "https://www.facebook.com/100044205950532/posts/1743587673791414/"
KEY = "1743587673791414"
GOOD = f"/photo/?fbid=1743587493791432&set=pcb.{KEY}"


def test_selects_exact_post_set_in_dom_order():
    hrefs = [
        GOOD.replace("pcb.", "a."),
        GOOD,
        GOOD,
        f"/photo/?set=pcb.{KEY}&fbid=1743587450458103",
        f"/photo/?fbid=33&set=pcb.{KEY}&set=other",
        "https://malicious.example" + GOOD,
    ]
    assert post_key(URL + "?rdid=tracking") == KEY
    assert matching_photos(hrefs, URL, KEY) == ["1743587493791432", "1743587450458103"]


def test_rejects_login_or_different_post():
    assert matching_photos([GOOD], "https://www.facebook.com/login/", KEY) == []
    assert matching_photos([GOOD], URL.replace(KEY, "999"), KEY) == []
    assert not post_key("https://www.facebook.com/groups/123/posts/456/")
