import json
import pytest

from modules.trae_test.utils.metadata_manager import MetadataManager


def _write(path, title):
    path.write_text(json.dumps({"title": title, "business_rules": []}), encoding="utf-8")


def test_scan_refuses_to_overwrite_registry_when_files_disappear(tmp_path):
    kb = tmp_path / "kb"
    original = kb / "data" / "original"
    original.mkdir(parents=True)
    _write(original / "a.json", "a")
    _write(original / "b.json", "b")
    manager = MetadataManager(str(kb))

    first = manager.scan_and_register_all(str(original))
    assert first["success"] is True
    assert first["registered_files"] == 2

    (original / "b.json").unlink()
    blocked = manager.scan_and_register_all(str(original))
    assert blocked["success"] is False
    registry = manager.load_registry()
    assert len(registry["files"]) == 2


def test_scan_allows_explicit_shrink(tmp_path):
    kb = tmp_path / "kb"
    original = kb / "data" / "original"
    original.mkdir(parents=True)
    _write(original / "a.json", "a")
    _write(original / "b.json", "b")
    manager = MetadataManager(str(kb))
    manager.scan_and_register_all(str(original))
    (original / "b.json").unlink()

    result = manager.scan_and_register_all(str(original), allow_shrink=True)
    assert result["success"] is True
    assert len(manager.load_registry()["files"]) == 1


@pytest.mark.parametrize(
    "bad",
    [
        "{",
        '{"files":{},"tags":{"x":7}}',
        '{"files":{},"tags":{"x":["gone"]}}',
        '{"files":{"a":{"tags":"x"}}}',
        '{"files":{"a":{"title":[]}}}',
    ],
)
def test_registry_diagnostic_does_not_mask_corruption(tmp_path, monkeypatch, bad):
    from modules.trae_test.utils.metadata_repository import MetadataRepository
    from modules.trae_test.utils.knowledge_retriever import KnowledgeRetriever
    from modules.trae_test.utils.path_utils import PathManager

    monkeypatch.setattr(PathManager, "_kb_base_dir", str(tmp_path))
    file = tmp_path / "metadata/file_registry.json"
    file.parent.mkdir()
    file.write_text(bad, encoding="utf8")
    repo = MetadataRepository(str(tmp_path))
    with pytest.raises(ValueError):
        repo.load_registry()
    assert repo.load_registry(strict=False) == {"files": {}, "tags": {}}
    with pytest.raises(ValueError):
        repo.get_registry()
    for read_only in (True, False):
        with pytest.raises(ValueError):
            KnowledgeRetriever(read_only=read_only)
    assert file.read_text(encoding="utf8") == bad
