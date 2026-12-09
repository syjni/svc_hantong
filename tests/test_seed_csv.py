import csv

import pytest

from seed.csv_data import CSVError, load_kit, read_csv


def test_data_kit_path_accepts_bom_and_preserves_quoted_columns(tmp_path):
    kit = tmp_path / "친구가 만든 데이터"
    kit.mkdir()
    persona_file = kit / "personas.csv"
    with persona_file.open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(["id", "code", "name", "description", "reviewed"])
        writer.writerow(["P-1", "elder", "가상 입주민", '느리게, "다시 말해 줘요"\n두 번째 줄', "true"])

    rows = load_kit(kit)["personas"]
    assert rows[0].values["description"] == '느리게, "다시 말해 줘요"\n두 번째 줄'
    assert rows[0].values["reviewed"] == "true"


def test_wrong_number_of_columns_reports_file_and_line(tmp_path):
    path = tmp_path / "personas.csv"
    path.write_text("id,code,reviewed\nP-1,elder\n", encoding="utf-8")
    with pytest.raises(CSVError, match=r"personas\.csv:2: expected 3 columns"):
        read_csv(path)


def test_directory_without_data_kit_files_fails_instead_of_seeding_defaults(tmp_path):
    with pytest.raises(CSVError, match="no data kit CSV"):
        load_kit(tmp_path)
