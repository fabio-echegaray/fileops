import tempfile
import unittest
from pathlib import Path

import pandas as pd

from fileops.scripts import read_summary_base, read_summary_list, merge_summary, write_config_map
from fileops.scripts._config_map import REGISTRY_COLUMNS
from fileops.scripts._schema import SCHEMA_SUMMARY, SUMMARY_SCHEMA_VERSION, set_workbook_schema
from fileops.scripts._utils import write_summary_base


class TestSummaryBasePath(unittest.TestCase):

    def setUp(self):
        self._tmpdir = Path(tempfile.mkdtemp())

    def _make(self, name, base):
        path = self._tmpdir / name
        df = pd.DataFrame({"ix": [0], "folder": ["day1/dish-1"], "filename": ["a.nd2"], "image_name": ["a"]})
        with pd.ExcelWriter(path, engine="openpyxl") as writer:
            df.to_excel(writer, sheet_name="Files-Timeseries", index=False)
            write_summary_base(writer.book, base)
            set_workbook_schema(writer.book, SCHEMA_SUMMARY, SUMMARY_SCHEMA_VERSION)
        return path

    def test_base_round_trips(self):
        path = self._make("s.xlsx", Path("/data/base"))
        self.assertEqual(read_summary_base(path), Path("/data/base"))

    def test_summary_without_base_returns_none(self):
        path = self._make("s.xlsx", None)
        self.assertIsNone(read_summary_base(path))

    def test_settings_sheet_does_not_disturb_reading(self):
        path = self._make("s.xlsx", Path("/data/base"))
        df, _ = read_summary_list(path)
        self.assertEqual(df["folder"].tolist(), ["day1/dish-1"])

    def test_merge_keeps_base(self):
        a = self._make("a.xlsx", Path("/data/base"))
        b = self._make("b.xlsx", None)
        out = self._tmpdir / "out.xlsx"
        merge_summary(a, b, out)
        self.assertEqual(read_summary_base(out), Path("/data/base"))

    def test_config_map_records_base_and_keeps_it_when_not_given(self):
        content = self._tmpdir / "cfg_content.xlsx"
        df = pd.DataFrame(columns=REGISTRY_COLUMNS)
        write_config_map(content, df, relative_to=Path("/data/base"))
        self.assertEqual(read_summary_base(content), Path("/data/base"))
        write_config_map(content, df)
        self.assertEqual(read_summary_base(content), Path("/data/base"))


if __name__ == "__main__":
    unittest.main()


class TestRelativeImageOfExistingConfigs(unittest.TestCase):
    """Configs written for a parent of the current base must land on the summary's relative paths."""

    def setUp(self):
        self._tmpdir = Path(tempfile.mkdtemp())
        self.base = self._tmpdir / "Fabio" / "Nikon SoRa"
        (self.base / "day1" / "dish-1").mkdir(parents=True)

    def _registry_image(self, image_line):
        from fileops.scripts import build_config_map

        cfg = self._tmpdir / "cfg" / "exp-A"
        cfg.mkdir(parents=True)
        (cfg / "export_definition.cfg").write_text(
            f"[DATA]\nimage = {image_line}\nseries = 0\n\n[MOVIE]\ntitle = t\ndescription = d\nfilename = f\n")
        return build_config_map(self._tmpdir / "cfg", relative_to=self.base)["image_path"].tolist()

    def test_path_relative_to_a_parent_of_the_base_is_rebased_when_media_exists(self):
        (self.base / "day1" / "dish-1" / "a.nd2").touch()
        self.assertEqual(self._registry_image("Nikon SoRa/day1/dish-1/a.nd2"), ["day1/dish-1/a.nd2"])

    def test_path_relative_to_a_parent_of_the_base_is_rebased_when_media_is_offline(self):
        self.assertEqual(self._registry_image("Nikon SoRa/day1/dish-1/a.nd2"), ["day1/dish-1/a.nd2"])

    def test_path_already_relative_to_the_base_is_kept(self):
        (self.base / "day1" / "dish-1" / "a.nd2").touch()
        self.assertEqual(self._registry_image("day1/dish-1/a.nd2"), ["day1/dish-1/a.nd2"])

    def test_absolute_path_is_made_relative_to_the_base(self):
        self.assertEqual(self._registry_image((self.base / "day1/dish-1/a.nd2").as_posix()),
                         ["day1/dish-1/a.nd2"])
