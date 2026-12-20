from contextlib import closing
import json
import sqlite3

import pytest

from backend.Research.training.tablet_pilot import export


def test_real_record_adapter_only_needs_observations_and_provenance(tmp_path):
    database = tmp_path/"sample.sqlite"
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE provenance(manifest)")
        source = dict(name="Process.zip", doi="10.6084/m9.figshare.16676320.v1", computed_md5="test")
        db.execute("INSERT INTO provenance VALUES (?)", (json.dumps([source]),))
        db.execute("CREATE TABLE observations(member,line,timestamp,main_comp,pre_comp,code,batch)")
        db.executemany("INSERT INTO observations VALUES (?,?,?,?,?,?,?)", [
            ("a", "2", "09:00:01", "0.1", "2", "1", "26"),
            ("a", "3", "09:00:02", "0.2", "3", "1", "26"),
            ("b", "2", "09:01", "0.3", "4", "13", "188"),
            ("b", "3", "09:01", "0.4", "5", "13", "188"),
        ])
        db.commit()

    root = tmp_path/"pilot"
    report = export(database, root)
    assert report["actions"]["rows"] == 7
    conversion, clock = report["results"]
    assert "pressure in Pa" in conversion["reason"]
    assert conversion["channels"]["main_comp"]["max"] == 0.2
    assert "2 rows share 1 distinct timestamps" in clock["reason"]
    actions = [json.loads(json.loads(line)["completion"]) for line in (root/"actions.jsonl").read_text().splitlines()]
    assert [a["tool"] for a in actions].count("halt_with_reason") == 2
    assert not any(a["tool"] in {"preview", "submit"} for a in actions)
    with pytest.raises(FileExistsError):
        export(database, root)
