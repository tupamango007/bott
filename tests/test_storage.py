import pytest

import storage
from storage import State


def test_state_persists(tmp_path):
    path = tmp_path / "state.json"
    s = State(str(path), banned=[1], ignore_words=["спам"])
    assert s.ban(2)
    assert not s.ban(2)
    assert s.add_word("Реклама")
    s.set_paused(True)
    s.inc("errors")
    s.link(-100, 5, 777, 888, wh=False)
    s.save()

    s2 = State(str(path))
    assert s2.banned == {1, 2}
    assert s2.ignore_words == ["спам", "реклама"]
    assert s2.paused
    assert s2.stats["errors"] == 1
    assert s2.get_dc(-100, 5)["m"] == 888
    assert s2.get_tg(888) == {"c": -100, "m": 5}


def test_unlink_and_trim(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "MAX_LINKS", 3)
    s = State(str(tmp_path / "s.json"))
    for i in range(5):
        s.link(1, i, 10, 100 + i)
    assert len(s.tg_to_dc) == 3
    assert s.get_dc(1, 0) is None
    assert s.unlink(1, 4)["m"] == 104
    assert s.get_tg(104) is None


@pytest.mark.parametrize("backend", ["json", "auto"])
def test_corrupt_file_preserved(tmp_path, backend):
    path = tmp_path / "bad.json"
    path.write_text("{not json")
    with pytest.raises(ValueError):
        storage.open_state(path, backend)
    assert path.read_text() == "{not json"
    assert not (tmp_path / "bad.db").exists()


def test_migration_once(tmp_path):
    path = tmp_path / "bot_state.json"
    old = State(path, banned=[5], ignore_words=["спам"])
    old.inc("errors", 3)
    old.link(-1, 2, 3, 4, wh=True)
    old.set_paused(True)
    raw = path.read_bytes()
    current = storage.open_state(path)
    assert current._snapshot() == old._snapshot()
    assert (tmp_path / "bot.db").is_file()
    current.unban(5)
    current.unlink(-1, 2)
    current.save_if_dirty()
    assert storage.open_state(path, "sqlite")._snapshot() == current._snapshot()
    assert path.read_bytes() == raw
    backup, = tmp_path.glob(".state-*.json.bak")
    assert backup.read_bytes() == raw


def test_missing_sqlite(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    monkeypatch.setattr(storage, "sqlite3", None)
    storage.open_state(path).ban(5)
    assert State(path).banned == {5}
    with pytest.raises(RuntimeError):
        storage.open_state(path, "sqlite")
    path.with_suffix(".db").touch()
    with pytest.raises(RuntimeError):
        storage.open_state(path)
    assert storage.open_state(path, "json").banned == {5}


def test_retry_locked_database(tmp_path):
    path = tmp_path / "state.json"
    state = storage.open_state(path)
    db = storage.sqlite3.connect(state.path)
    try:
        db.execute("BEGIN IMMEDIATE")
        state.ban(7)
        assert state.dirty
    finally:
        db.close()
    state.save_if_dirty()
    assert not state.dirty
    assert storage.open_state(path).banned == {7}


def test_corrupt_database_no_fallback(tmp_path):
    path = tmp_path / "state.json"
    State(path).ban(8)
    path.with_suffix(".db").write_bytes(b"broken database!")
    with pytest.raises(storage.sqlite3.DatabaseError):
        storage.open_state(path)
