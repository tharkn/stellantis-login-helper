import pytest

from stellantis_login.redirect import BadRequest, code_from, expected_redirect

ALLOWED = ["citroen.com", "peugeot.com"]
AUTH = ("https://idpcvs.citroen.com/am/oauth2/authorize?client_id=abc&response_type=code"
        "&redirect_uri=mymacsdk%3A%2F%2Foauth2redirect%2Ffr&scope=openid")
REDIRECT = "mymacsdk://oauth2redirect/fr"


def test_expected_redirect_ok():
    assert expected_redirect(AUTH, ALLOWED) == REDIRECT


@pytest.mark.parametrize("url", [
    "http://idpcvs.citroen.com/authorize?redirect_uri=mymacsdk%3A%2F%2Fx",   # not https
    "https://evil.example/authorize?redirect_uri=mymacsdk%3A%2F%2Fx",        # host
    "https://citroen.com.evil.example/a?redirect_uri=mymacsdk%3A%2F%2Fx",    # suffix trick
    "https://idpcvs.citroen.com/authorize?client_id=abc",                    # no redirect
    "https://idpcvs.citroen.com/a?redirect_uri=https%3A%2F%2Fevil.example",  # web redirect
])
def test_expected_redirect_rejects(url):
    with pytest.raises(BadRequest):
        expected_redirect(url, ALLOWED)


def test_code_from_query_and_fragment():
    assert code_from(REDIRECT + "?code=XYZ&scope=openid", REDIRECT) == "XYZ"
    assert code_from(REDIRECT + "#code=XYZ", REDIRECT) == "XYZ"


def test_code_from_ignores_other_urls():
    assert code_from("https://idpcvs.citroen.com/?code=XYZ", REDIRECT) is None
    assert code_from(REDIRECT + "?error=access_denied", REDIRECT) is None
    assert code_from(None, REDIRECT) is None
