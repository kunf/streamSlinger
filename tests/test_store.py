import json
import re

from app.store import Store, Stream, resolve_config_dir


def mk(source: str, **kw) -> Stream:
    base = dict(
        id="", source_url=source, title="t", kind="hls", method="yt-dlp", is_live=True,
        created_at="2026-01-01T00:00:00Z", upstream_url="https://cdn/x.m3u8", headers={"Referer": "https://r/"},
    )
    base.update(kw)
    return Stream(**base)


def test_add_list_newest_first_and_live(tmp_path):
    st = Store(tmp_path)
    a = st.add(mk("https://a.example/1"))
    b = st.add(mk("https://a.example/2"))
    assert re.fullmatch(r"[a-z0-9]{6}", a.id) and a.id != b.id
    assert [s.id for s in st.list()] == [b.id, a.id]
    assert st.live_id == b.id
    assert st.set_live(a.id) is a and st.live_id == a.id
    assert st.set_live("nope") is None


def test_max_items_and_live_eviction(tmp_path):
    st = Store(tmp_path, max_items=20)
    first = st.add(mk("https://x/0"))
    st.set_live(first.id)
    for i in range(1, 21):
        st.add(mk(f"https://x/{i}"), make_live=False)
    items = st.list()
    assert len(items) == 20
    assert first.id not in {s.id for s in items}
    assert st.live_id is None  # evicted stream can't stay live


def test_same_source_reuses_id(tmp_path):
    st = Store(tmp_path)
    a = st.add(mk("https://same/page"))
    st.add(mk("https://other/page"))
    again = st.add(mk("https://same/page", upstream_url="https://cdn/new.m3u8"))
    assert again.id == a.id
    assert [s.source_url for s in st.list()] == ["https://same/page", "https://other/page"]
    assert st.get(a.id).upstream_url == "https://cdn/new.m3u8"


def test_persistence_roundtrip(tmp_path):
    st = Store(tmp_path)
    a = st.add(mk("https://a/1"))
    st.update_upstream(a.id, "https://cdn/refreshed.m3u8", {"Cookie": "c=1"})
    data = json.loads((tmp_path / "streams.json").read_text())
    assert data["live_id"] == a.id and data["items"][0]["headers"] == {"Cookie": "c=1"}

    st2 = Store(tmp_path)
    s = st2.get(a.id)
    assert s.upstream_url == "https://cdn/refreshed.m3u8"
    assert st2.live_id == a.id


def test_delete_clears_live(tmp_path):
    st = Store(tmp_path)
    a = st.add(mk("https://a/1"))
    assert st.delete(a.id) and st.live_id is None and st.list() == []
    assert not st.delete(a.id)
    assert Store(tmp_path).list() == []


def test_corrupt_file_starts_empty(tmp_path):
    (tmp_path / "streams.json").write_text("{not json")
    assert Store(tmp_path).list() == []


def test_public_hides_upstream(tmp_path):
    s = Store(tmp_path).add(mk("https://a/1"))
    pub = s.public("http://tv.lan:8088")
    assert "upstream_url" not in pub and "headers" not in pub
    assert pub["play_url"] == f"http://tv.lan:8088/s/{s.id}/index.m3u8"
    assert pub["live_url"] == "http://tv.lan:8088/live.m3u8"
    assert set(pub) == {"id", "source_url", "title", "kind", "method", "is_live", "created_at", "mode", "play_url", "live_url"}


def test_config_dir_env_and_fallback(tmp_path, monkeypatch):
    good = tmp_path / "cfg"
    monkeypatch.setenv("CONFIG_DIR", str(good))
    assert resolve_config_dir() == good

    blocker = tmp_path / "afile"
    blocker.write_text("x")
    monkeypatch.setenv("CONFIG_DIR", str(blocker / "sub"))  # parent is a file: not creatable
    monkeypatch.chdir(tmp_path)
    assert resolve_config_dir() == tmp_path / "data"
    assert Store().path == tmp_path / "data" / "streams.json"
