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


def test_corrupt_file_is_a_miss(tmp_path):
    c = LyricsCache(tmp_path)
    c.put("t", entry("ready"))
    c.save("t")
    path = next(tmp_path.iterdir())
    path.write_text(path.read_text()[:10])  # truncated, as by a crash mid-write

    assert LyricsCache(tmp_path).load("t") is None
    assert not path.exists()


def test_undecodable_file_is_a_miss(tmp_path):
    (tmp_path / "t.json").write_bytes(b"\xff\xfe")
    assert LyricsCache(tmp_path).load("t") is None


def test_save_leaves_only_the_json_file(tmp_path):
    c = LyricsCache(tmp_path)
    c.put("t", entry("ready"))
    c.save("t")
    c.save("t")  # overwriting works too
    assert [p.name for p in tmp_path.iterdir()] == ["t.json"]
    assert LyricsCache(tmp_path).load("t") == entry("ready")


def test_trim_drops_least_recently_used_except_kept(tmp_path):
    c = LyricsCache(tmp_path)
    for tid in "abcd":
        c.put(tid, entry("ready"))
    c.get("a")  # order is now b, c, d, a

    c.trim(2, keep=lambda tid: tid == "b")
    assert set(c.ids()) == {"b", "a"}
