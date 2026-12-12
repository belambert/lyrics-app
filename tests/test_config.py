from pathlib import Path

from lyrics_app.config import Settings


def test_unset_and_empty_variables_use_defaults():
    assert Settings.from_env({}) == Settings()
    assert Settings.from_env({"PORT": "", "HOST": ""}) == Settings()


def test_debug_is_off_unless_set_to_1():
    assert not Settings().debug and not Settings.from_env({"DEBUG": "0"}).debug
    assert Settings.from_env({"DEBUG": "1"}).debug


def test_variables_are_parsed():
    s = Settings.from_env(
        {
            "LYRICS_MOCK": "1",
            "PORT": "8080",
            "CACHE_DIR": "/data",
            "PUBLIC_URL": "https://lyrics.example/",
            "NO_BROWSER": "1",
            "SPOTIFY_CLIENT_ID": " abc \n",
            "FLAG_EMAIL": " me@example.com ",
            "RESEND_API_KEY": "re_x",
        }
    )
    assert s.mock and not s.open_browser
    assert s.port == 8080 and s.cache_dir == Path("/data")
    assert s.redirect_uri == "https://lyrics.example/spotify/callback"
    assert s.spotify_client_id == "abc" and s.flag_email == "me@example.com"
    assert s.can_flag and not Settings(flag_email="me@example.com").can_flag
