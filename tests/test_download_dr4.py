import pytest

from gaia_wobble import download_dr4 as dl


class _Session:
    posts = []
    status = 200

    def post(self, url, data, timeout, allow_redirects):
        _Session.posts.append((url, data, allow_redirects))
        return type("R", (), {"status_code": _Session.status})()


@pytest.fixture
def fake(monkeypatch):
    _Session.posts, _Session.status = [], 200
    monkeypatch.setattr(dl.requests, "Session", _Session)
    monkeypatch.setenv("GAIA_USER", "u")
    monkeypatch.setenv("GAIA_PASSWORD", "p")
    dl._session.cache_clear()
    yield monkeypatch
    dl._session.cache_clear()


@pytest.mark.parametrize("url", ["https://gaia.aip.de/tap", "http://gea.esac.esa.int/tap-server/tap",
                                 "https://gea.esac.esa.int.example.org/tap"])
def test_credentials_only_go_to_esa_over_https(fake, url):
    fake.setattr(dl, "TAP", url)
    assert dl._session() is None and _Session.posts == []


def test_esa_login_and_failure(fake):
    fake.setattr(dl, "TAP", "https://gea.esac.esa.int/tap-server/tap")
    assert dl._session() is not None
    assert _Session.posts == [(dl.ESA_LOGIN, {"username": "u", "password": "p"}, False)]
    dl._session.cache_clear()
    _Session.status = 401
    with pytest.raises(SystemExit):
        dl._session()
