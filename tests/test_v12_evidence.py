import hashlib
import json
import shutil

import pandas as pd
import pytest

from scripts.prepare_research import derive_cohorts
from scripts.verify_v12_evidence import verify
from src.data import ROOT, cohort_digest
from src.research_protocol import digest_json, file_digest, write_new_json


@pytest.fixture
def evidence(tmp_path):
    for name in (
        "configs/ml-v12-2026-10-09.json",
        "reports/ml_v12_manifest.json",
        "reports/ml_v12_baseline.json",
    ):
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    baseline = json.loads((ROOT / "reports/ml_v12_baseline.json").read_text(encoding="utf-8"))
    for name in baseline["historical_evidence_sha256"]:
        shutil.copyfile(ROOT / name, tmp_path / name)
    return tmp_path


def change_json(root, name, change):
    path = root / name
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(json.dumps(document), encoding="utf-8")


def test_committed_survivors_do_not_establish_final_metrics(evidence):
    before = {path: path.read_bytes() for path in evidence.rglob("*") if path.is_file()}
    result = verify(evidence)
    assert result["cohorts"]["validation_users"] == 171
    assert result["cohorts"]["test_users"] == 326
    assert len(result["historical_evidence_sha256"]) == 11
    assert result["dataset"]["status"] == "not_checked"
    assert result["final_metrics_verified"] is False
    assert all(path.read_bytes() == content for path, content in before.items())


@pytest.mark.parametrize("corruption", ["empty", "oversized", "digest", "same", "historical"])
def test_invalid_cohort_evidence_is_rejected(evidence, corruption):
    def corrupt(manifest):
        if corruption == "empty":
            manifest["test_users"] = 0
        elif corruption == "oversized":
            manifest["test_users"] = 401
        elif corruption == "digest":
            manifest["test_user_ids_sha256"] = "not a digest"
        elif corruption == "same":
            manifest["test_user_ids_sha256"] = manifest["validation_user_ids_sha256"]
        else:
            old = json.loads((evidence / "reports/ml_v3.json").read_text(encoding="utf-8"))
            manifest["test_user_ids_sha256"] = old["test_user_ids_sha256"]

    change_json(evidence, "reports/ml_v12_manifest.json", corrupt)
    with pytest.raises(ValueError, match="Empty|Oversized|Invalid|recorded twice"):
        verify(evidence)


def test_committed_receipt_matches_the_current_evidence():
    receipt = json.loads((ROOT / "reports/ml_v12_integrity.json").read_text(encoding="utf-8"))
    current = verify()
    assert {k: v for k, v in receipt.items() if k != "dataset"} == {
        k: v for k, v in current.items() if k != "dataset"
    }


def test_reports_never_contain_user_id_lists():
    def lists(value, path="", ids=False):
        if isinstance(value, dict):
            for key, item in value.items():
                yield from lists(item, f"{path}/{key}", ids or "user_id" in key)
        elif isinstance(value, list):
            if ids:
                yield path
            for item in value:
                yield from lists(item, path, ids)

    assert list(lists({"a": [{"user_ids": {"test": [1, 2]}}]})) == ["/a/user_ids/test"]
    reports = sorted((ROOT / "reports").glob("*.json"))
    assert reports
    found = [p.name + x for p in reports for x in lists(json.loads(p.read_text(encoding="utf-8")))]
    assert found == []


def test_cohorts_are_found_again_from_events_and_checked_by_digest():
    assert cohort_digest([3, 1, 2]) == cohort_digest([1, 2, 3]) != cohort_digest([1, 2, 4])
    columns = ["user_id", "movie_id", "rating", "timestamp"]
    train = pd.DataFrame(
        [(u, m, 4, m) for u in range(1, 1300) for m in range(1, 11)], columns=columns
    )
    validation = pd.DataFrame([(u, 11, 5, 11) for u in range(1, 1300)], columns=columns)
    test = pd.DataFrame([(u, 12, 5, 12) for u in range(1, 1300)], columns=columns)
    config = {"maximum_validation_users": 5, "maximum_test_users": 7, "minimum_history": 10}

    def order(uid):
        return hashlib.sha256(f"CineMatch-v3:{uid}".encode()).hexdigest()

    ranked = sorted(range(1, 1300), key=order)
    historical = {
        "validation_users": 300,
        "validation_user_ids_sha256": cohort_digest(ranked[:300]),
        "test_users": 600,
        "test_user_ids_sha256": cohort_digest(ranked[:600]),
    }
    old, val_users, test_users = derive_cohorts(train, validation, test, config, historical)
    new = {user.user_id for user in val_users}, {user.user_id for user in test_users}
    assert [len(ids) for ids in new] == [5, 7]
    assert not new[0] & new[1] and not (new[0] | new[1]) & set(ranked[:600])
    historical["test_user_ids_sha256"] = cohort_digest(ranked[1:601])
    with pytest.raises(ValueError, match="not reproduced"):
        derive_cohorts(train, validation, test, config, historical)


def test_changed_config_and_historical_evidence_are_rejected(evidence):
    config_path = evidence / "configs/ml-v12-2026-10-09.json"
    original = config_path.read_bytes()
    change_json(evidence, "configs/ml-v12-2026-10-09.json", lambda d: d.update(epochs=99))
    with pytest.raises(ValueError, match="Configuration differs"):
        verify(evidence)
    config_path.write_bytes(original)
    (evidence / "reports/ml_v3.csv").write_text("changed historical evidence", encoding="utf-8")
    with pytest.raises(ValueError, match="Historical evidence checksum"):
        verify(evidence)


def test_data_is_only_hashed_and_existing_output_is_preserved(evidence, tmp_path):
    data = tmp_path / "public-inputs"
    data.mkdir()
    archive = data / "archive.zip"
    archive.write_bytes(b"synthetic checksum fixture, not a real dataset")
    for name in ("movies.dat", "ratings.dat", "README"):
        (data / name).write_bytes(b"not parseable interactions")
    config_path = evidence / "configs/ml-v12-2026-10-09.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["archive_sha256"] = file_digest(archive)
    config_path.write_text(json.dumps(config), encoding="utf-8")
    change_json(
        evidence,
        "reports/ml_v12_manifest.json",
        lambda d: d.update(
            config=config,
            config_sha256=digest_json(config),
            input_sha256={
                name: file_digest(data / name) for name in ("movies.dat", "ratings.dat", "README")
            },
        ),
    )
    result = verify(evidence, data, archive)
    assert result["dataset"]["status"] == "verified"
    output = tmp_path / "recovered.json"
    write_new_json(output, result)
    original = output.read_bytes()
    with pytest.raises(FileExistsError):
        write_new_json(output, result)
    assert output.read_bytes() == original
    (data / "ratings.dat").write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="Dataset input checksum"):
        verify(evidence, data, archive)
    with pytest.raises(ValueError, match="Supply both"):
        verify(evidence, data)
