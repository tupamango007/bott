import logging

import pytest

from maintenance import SafeFormatter, backup_due
from storage import SQLiteState, open_state


@pytest.mark.parametrize("backend", ["json", "sqlite"])
def test_backup_rotation_and_restore(tmp_path, backend):
    source = tmp_path / "bot_state.json"
    state = open_state(source, backend)
    sql = isinstance(state, SQLiteState)
    state.ban(1)
    assert backup_due(state.path, sql, 24, 2)
    assert not backup_due(state.path, sql, 24, 2)
    for i in (2, 3):
        state.ban(i)
        assert backup_due(state.path, sql, 0, 2)
    copies = sorted((tmp_path / ".bot-backups" / state.path.name).iterdir())
    assert len(copies) == 2
    state.path.write_bytes(copies[0].read_bytes())
    assert open_state(source, backend).banned == {1, 2}


def test_hide_tokens():
    fmt = SafeFormatter(("secret",))
    record = logging.makeLogRecord({"msg": "secret /webhooks/123/private"})
    line = fmt.format(record)
    assert "secret" not in line and "private" not in line
