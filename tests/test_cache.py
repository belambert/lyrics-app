from lyrics_app.cache import LyricsCache


def entry(status):
    return {"track": {"id": "spotify:track:x"}, "lyrics": {"status": status}}


def test_ready_entries_survive_a_restart(tmp_path):
    c = LyricsCache(tmp_path)
    c.put("spotify:track:x", entry("ready"))
    c.save("spotify:track:x")

    again = LyricsCache(tmp_path)
    assert again.get("spotify:track:x") is None  # nothing in memory yet
    assert again.load("spotify:track:x") == entry("ready")
    assert again["spotify:track:x"] == entry("ready")


def test_unfinished_lookups_are_not_saved(tmp_path):
    c = LyricsCache(tmp_path)
    c.put("t", entry("not_found"))
    c.save("t")
    assert LyricsCache(tmp_path).load("t") is None


def test_forget_clears_memory_and_disk(tmp_path):
    c = LyricsCache(tmp_path)
    c.put("t", entry("ready"))
    c.save("t")
    c.forget("t")
    assert c.get("t") is None and c.load("t") is None
