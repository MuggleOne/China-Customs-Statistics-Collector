from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from src.customs_exporter import (
    build_query_url,
    initialize_state,
    inspect_csv,
    load_settings,
    load_state,
    merge_query,
    new_task,
    page_matches_task,
    parse_count,
    parse_periods,
    query_for_task,
    split_front_task,
)


BASE_URL = (
    "http://stats.customs.gov.cn/queryData/queryDataList?"
    "pageNum=9&codeLength=4&orderType=CODE%20ASC%20DEFAULT&iEType=1&"
    "year=2019&startMonth=1&endMonth=1&outerField1=CODE_TS&outerValue1="
)


class CustomsExporterTests(unittest.TestCase):
    def make_settings(self, directory: Path):
        codes = directory / "codes.csv"
        codes.write_text("商品编码,年份\n01012100,2018\n01012900,2018\n01013010,2018\n", encoding="utf-8")
        config = directory / "config.json"
        config.write_text(
            json.dumps(
                {
                    "base_url": BASE_URL,
                    "commodity_csv": "codes.csv",
                    "commodity_year": 2018,
                    "output_dir": "output",
                    "state_file": "state.json",
                    "queries": [
                        {
                            "name": "sample",
                            "direction": "export",
                            "year": 2018,
                            "start_month": 2,
                            "end_month": 3,
                            "start_index": 1,
                            "end_index": 3,
                            "batch_size": 2,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return load_settings(config)

    def test_build_query_url_replaces_variable_fields(self) -> None:
        query = {
            "direction": "export",
            "year": 2018,
            "start_month": 2,
            "end_month": 12,
            "code_length": 8,
        }
        url = build_query_url(BASE_URL, query, ["01012100", "01012900"])
        params = parse_qs(urlparse(url).query, keep_blank_values=True)
        self.assertEqual(params["pageNum"], ["1"])
        self.assertEqual(params["iEType"], ["0"])
        self.assertEqual(params["year"], ["2018"])
        self.assertEqual(params["startMonth"], ["2"])
        self.assertEqual(params["endMonth"], ["12"])
        self.assertEqual(params["outerValue1"], ["01012100,01012900"])
        self.assertIn("CODE%20ASC%20DEFAULT", url)

    def test_initialize_state_batches_codes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            settings = self.make_settings(Path(temporary))
            state = initialize_state(settings)
            self.assertEqual(len(state["queue"]), 2)
            self.assertEqual(state["queue"][0]["codes"], ["01012100", "01012900"])
            self.assertEqual(state["queue"][1]["codes"], ["01013010"])
            self.assertEqual(
                (state["queue"][0]["start_month"], state["queue"][0]["end_month"]),
                (2, 3),
            )

    def test_single_code_over_limit_splits_by_month(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            settings = self.make_settings(Path(temporary))
            query = settings.queries[0]
            task = new_task(query, ["01012100"], 1, 1, start_month=1, end_month=12)
            state = {
                "version": 1,
                "config_fingerprint": settings.fingerprint,
                "queue": [task],
                "active": {"task_id": task["task_id"], "phase": "page_loaded"},
                "completed": {},
                "failures": {task["task_id"]: {"error": "over limit"}},
                "merged": {},
            }
            split_front_task(settings, state, task)
            self.assertEqual(len(state["queue"]), 2)
            self.assertEqual(
                [
                    (child["start_month"], child["end_month"], child["codes"])
                    for child in state["queue"]
                ],
                [(1, 6, ["01012100"]), (7, 12, ["01012100"])],
            )
            self.assertNotEqual(state["queue"][0]["task_id"], state["queue"][1]["task_id"])
            self.assertNotIn(task["task_id"], state["failures"])

            effective = query_for_task(query, state["queue"][0])
            url = build_query_url(settings.base_url, effective, state["queue"][0]["codes"])
            params = parse_qs(urlparse(url).query, keep_blank_values=True)
            self.assertEqual(params["startMonth"], ["1"])
            self.assertEqual(params["endMonth"], ["6"])

    def test_single_code_single_month_cannot_split_further(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            settings = self.make_settings(Path(temporary))
            query = settings.queries[0]
            task = new_task(query, ["01012100"], 1, 1, start_month=2, end_month=2)
            state = {
                "queue": [task],
                "active": None,
                "completed": {},
                "failures": {},
                "merged": {},
            }
            with self.assertRaisesRegex(RuntimeError, "still exceeds"):
                split_front_task(settings, state, task)

    def test_load_state_migrates_legacy_month_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            settings = self.make_settings(Path(temporary))
            legacy_task = {
                "task_id": "legacy-task",
                "query_name": "sample",
                "start_index": 1,
                "end_index": 1,
                "first_code": "01012100",
                "last_code": "01012100",
                "codes": ["01012100"],
            }
            legacy_receipt = {
                "task_id": "legacy-completed",
                "query_name": "sample",
                "start_index": 2,
                "end_index": 2,
                "record_count": 0,
                "target_file": None,
            }
            settings.state_file.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "config_fingerprint": settings.fingerprint,
                        "queue": [legacy_task],
                        "active": None,
                        "completed": {"legacy-completed": legacy_receipt},
                        "failures": {},
                        "merged": {},
                    }
                ),
                encoding="utf-8",
            )
            migrated = load_state(settings)
            self.assertEqual(
                (migrated["queue"][0]["start_month"], migrated["queue"][0]["end_month"]),
                (2, 3),
            )
            self.assertEqual(
                (
                    migrated["completed"]["legacy-completed"]["start_month"],
                    migrated["completed"]["legacy-completed"]["end_month"],
                ),
                (2, 3),
            )

    def test_parse_count(self) -> None:
        self.assertEqual(parse_count("共查询到 9,876 条数据"), 9876)
        self.assertIsNone(parse_count("验证已失效"))

    def test_parse_periods(self) -> None:
        text = (
            "起止时间: 2023年7月-12月\n"
            "起止时间：2024年2月\n"
            "起止时间：2025年1月 至 2025年6月"
        )
        self.assertEqual(
            parse_periods(text),
            [(2023, 7, 12), (2024, 2, 2), (2025, 1, 6)],
        )

    def test_page_match_rejects_stale_month_range(self) -> None:
        query = {
            "year": 2023,
            "start_month": 1,
            "end_month": 12,
        }
        task = {
            "first_code": "39269010",
            "start_month": 7,
            "end_month": 12,
        }
        stale_text = "起止时间: 2023年1月-6月 商品: 39269010 共查询到 3,178 条数据"
        current_text = "起止时间: 2023年7月-12月 商品: 39269010 共查询到 3,409 条数据"
        self.assertEqual(page_matches_task(stale_text, task, query), (False, 3178))
        self.assertEqual(page_matches_task(current_text, task, query), (True, 3409))

    def test_page_match_requires_exact_single_month(self) -> None:
        query = {"year": 2023, "start_month": 1, "end_month": 12}
        task = {"first_code": "39269010", "start_month": 7, "end_month": 7}
        range_text = "起止时间: 2023年7月-12月 39269010 共查询到 3,409 条数据"
        month_text = "起止时间: 2023年7月 39269010 共查询到 900 条数据"
        self.assertEqual(page_matches_task(range_text, task, query), (False, 3409))
        self.assertEqual(page_matches_task(month_text, task, query), (True, 900))

    def test_inspect_gb18030_csv(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "raw.csv"
            with path.open("w", encoding="gb18030", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["商品编码", "金额", ""])
                writer.writerow(["01012100", "12.5", ""])
            count, encoding, header = inspect_csv(path)
            self.assertEqual((count, encoding, header), (1, "gb18030", ["商品编码", "金额"]))

    def test_merge_verified_raw_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = self.make_settings(root)
            raw_dir = settings.output_dir / "raw" / "sample"
            raw_dir.mkdir(parents=True)
            completed = {}
            for index, code in enumerate(("01012100", "01012900"), start=1):
                path = raw_dir / f"part{index}.csv"
                with path.open("w", encoding="gb18030", newline="") as handle:
                    writer = csv.writer(handle)
                    writer.writerow(["商品编码", "金额", ""])
                    writer.writerow([code, str(index), ""])
                completed[f"part{index}"] = {
                    "task_id": f"part{index}",
                    "query_name": "sample",
                    "start_index": index,
                    "end_index": index,
                    "record_count": 1,
                    "target_file": str(path),
                    "encoding": "gb18030",
                }
            state = {
                "version": 1,
                "config_fingerprint": settings.fingerprint,
                "queue": [],
                "active": None,
                "completed": completed,
                "failures": {},
                "merged": {},
            }
            result = merge_query(settings, state, "sample")
            self.assertEqual(result["rows_written"], 2)
            count, encoding, _ = inspect_csv(Path(result["output"]))
            self.assertEqual(count, 2)
            self.assertEqual(encoding, "utf-8-sig")

    def test_merge_accepts_optional_note_column(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = self.make_settings(root)
            raw_dir = settings.output_dir / "raw" / "sample"
            raw_dir.mkdir(parents=True)
            plain = raw_dir / "plain.csv"
            noted = raw_dir / "noted.csv"
            with plain.open("w", encoding="gb18030", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["商品编码", "金额", ""])
                writer.writerow(["01012100", "1", ""])
            with noted.open("w", encoding="gb18030", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["商品编码", "金额", "备注", ""])
                writer.writerow(["01012900", "2", "-", ""])
            completed = {}
            for index, path in enumerate((plain, noted), start=1):
                completed[f"part{index}"] = {
                    "task_id": f"part{index}",
                    "query_name": "sample",
                    "start_index": index,
                    "end_index": index,
                    "record_count": 1,
                    "target_file": str(path),
                    "encoding": "gb18030",
                }
            state = {
                "version": 1,
                "config_fingerprint": settings.fingerprint,
                "queue": [],
                "active": None,
                "completed": completed,
                "failures": {},
                "merged": {},
            }
            result = merge_query(settings, state, "sample")
            with Path(result["output"]).open(
                "r", encoding="utf-8-sig", newline=""
            ) as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(rows[0], ["商品编码", "金额", "备注"])
            self.assertEqual(rows[1], ["01012100", "1", ""])
            self.assertEqual(rows[2], ["01012900", "2", "-"])

    def test_merge_aggregates_partial_month_exports(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = self.make_settings(root)
            raw_dir = settings.output_dir / "raw" / "sample"
            raw_dir.mkdir(parents=True)
            header = [
                "商品编码",
                "商品名称",
                "贸易伙伴编码",
                "贸易伙伴名称",
                "贸易方式编码",
                "贸易方式名称",
                "注册地编码",
                "注册地名称",
                "第一数量",
                "第一计量单位",
                "第二数量",
                "第二计量单位",
                "美元",
                "备注",
                "",
            ]
            rows = [
                ["39269010", "塑料制品", "502", "美国", "10", "一般贸易", "44", "广东省", "1,200", "千克", "0", "", "17,165", "-", ""],
                ["39269010", "塑料制品", "502", "美国", "10", "一般贸易", "44", "广东省", "800", "千克", "0", "", "2,835", "-", ""],
            ]
            paths = []
            for index, row in enumerate(rows, start=1):
                path = raw_dir / f"part{index}.csv"
                with path.open("w", encoding="gb18030", newline="") as handle:
                    writer = csv.writer(handle)
                    writer.writerow(header)
                    writer.writerow(row)
                paths.append(path)
            completed = {}
            for index, path in enumerate(paths, start=1):
                completed[f"part{index}"] = {
                    "task_id": f"part{index}",
                    "query_name": "sample",
                    "start_index": 1,
                    "end_index": 1,
                    "start_month": 1 if index == 1 else 7,
                    "end_month": 6 if index == 1 else 12,
                    "record_count": 1,
                    "target_file": str(path),
                    "encoding": "gb18030",
                }
            state = {
                "version": 1,
                "config_fingerprint": settings.fingerprint,
                "queue": [],
                "active": None,
                "completed": completed,
                "failures": {},
                "merged": {},
            }
            result = merge_query(settings, state, "sample")
            with Path(result["output"]).open(
                "r", encoding="utf-8-sig", newline=""
            ) as handle:
                merged = list(csv.DictReader(handle))
            self.assertTrue(result["aggregated"])
            self.assertEqual(result["source_rows"], 2)
            self.assertEqual(result["rows_written"], 1)
            self.assertEqual(result["duplicates_skipped"], 1)
            self.assertEqual(merged[0]["第一数量"], "2,000")
            self.assertEqual(merged[0]["第二数量"], "0")
            self.assertEqual(merged[0]["美元"], "20,000")
            self.assertEqual(merged[0]["备注"], "-")


if __name__ == "__main__":
    unittest.main(verbosity=2)
