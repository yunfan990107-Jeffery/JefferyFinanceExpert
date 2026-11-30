import os

import pytest

from core.research_assets import maintenance


def cache_pair(root, names, keep_value=b"same", replace_value=b"same"):
    for name in names:
        for folder, content in ((maintenance.D7_KEEP, keep_value),
                                (maintenance.D7_DUPLICATE, replace_value)):
            path = root / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)


def test_d7_compaction_is_reversible_and_counts_shared_bytes_once(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "D7_FILES", ("selected-events.parquet",))
    cache_pair(tmp_path, maintenance.D7_FILES)
    keep = tmp_path / maintenance.D7_KEEP / maintenance.D7_FILES[0]
    duplicate = tmp_path / maintenance.D7_DUPLICATE / maintenance.D7_FILES[0]
    assert maintenance.compact_d7(tmp_path)["candidate_bytes"] == 4
    assert not keep.samefile(duplicate)

    result = maintenance.compact_d7(tmp_path, apply=True)
    assert result["released_file_bytes"] == 4
    assert keep.samefile(duplicate)
    assert maintenance.compact_d7(tmp_path, apply=True)["released_file_bytes"] == 0
    sizing = maintenance.capacity(tmp_path)["roots"]["data/quant/research_cache"]
    assert sizing["logical_bytes"] == 8
    assert sizing["unique_file_bytes"] == 4
    assert sizing["shared_file_bytes"] == 4

    replacement = duplicate.with_suffix(".partial")
    replacement.write_bytes(b"different")
    os.replace(replacement, duplicate)
    assert keep.read_bytes() == b"same"
    assert duplicate.read_bytes() == b"different"


def test_d7_compaction_checks_entire_batch_before_touching_any_path(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "D7_FILES", ("scores-2016.parquet", "selected-events.parquet"))
    cache_pair(tmp_path, maintenance.D7_FILES)
    (tmp_path / maintenance.D7_DUPLICATE / "selected-events.parquet").write_bytes(b"diff")
    with pytest.raises(ValueError, match="内容不同"):
        maintenance.compact_d7(tmp_path, apply=True)
    assert not (tmp_path / maintenance.D7_KEEP / "scores-2016.parquet").samefile(
        tmp_path / maintenance.D7_DUPLICATE / "scores-2016.parquet"
    )
