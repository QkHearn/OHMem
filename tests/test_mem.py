import csv
import json
import os
import sys
import copy
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mem as mem_mod

# 与 hidumper --mem 典型输出一致：表头三行（Pss/Total 同列语义 + 子列 + 10 个单位），主表后接 native heap: 明细等（解析在 native heap: 处结束）。
SAMPLE_HIDUMPER_MEM = r"""
-------------------------------[memory]-------------------------------
Pss Shared Shared Private Private Swap SwapPss Heap Heap Heap Total
     Clean Dirty Clean Dirty Total Total Size Alloc Free
( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB )
------------------------------------------------------------------------------------------------------------------------------------------------------
GL 12855 0 0 0 12855 0 0 0 0 0
Graph 48780 0 0 0 48780 0 0 0 0 0
ark ts heap 118431 4084 0 118248 0 0 0 0 0 0
guard 0 0 0 0 0 0 0 0 0 0
native heap 512239 34008 0 510644 0 1852 1852 569864 526217 5862
.hap 16 0 0 16 0 0 0 0 0 0
AnonPage other 12186 5580 0 11992 0 16 16 0 0 0
stack 700 0 0 700 0 0 0 0 0 0
.db 128 0 0 128 0 0 0 0 0 0
.so 59332 158108 21104 22728 6788 20 20 0 0 0
dev 149 0 552 132 0 0 0 0 0 0
.ttf 4518 4872 0 2680 0 0 0 0 0 0
FilePage other 117276 30748 5248 96788 6768 0 0 0 0 0
--------------------------------------------------------------------------------------------------------------------------------------------------------------------
Total 888498 237400 26904 764056 75191 1888 1888 569864 526217 5862
native heap: jemalloc meta: 6147 400 0 6128 0 0 0 0 0 0
jemalloc heap: 503170 28516 0 501812 0 1840 1840 0 0 0
brk heap: 2886 5092 0 2668 0 12 12 0 0 0
musl heap: 36 0 0 36 0 0 0 0 0 0
Purgeable: PurgSum:0 kB PurgPin:0 kB DMA: Dma:48780 kB
"""


class TestParseMemTable(unittest.TestCase):
    def test_sample_ten_features_gl(self):
        t = mem_mod.parse_mem_table(SAMPLE_HIDUMPER_MEM)
        gl = t["GL"]
        self.assertEqual(gl["pss_total"], 12855)
        self.assertEqual(gl["shared_clean"], 0)
        self.assertEqual(gl["private_dirty"], 12855)
        self.assertEqual(gl["heap_free"], 0)
        self.assertEqual(set(gl.keys()), set(mem_mod.MEM_TABLE_FEATURE_KEYS))

    def test_sample_ark_ts_heap(self):
        t = mem_mod.parse_mem_table(SAMPLE_HIDUMPER_MEM)
        row = t["ark ts heap"]
        self.assertEqual(row["pss_total"], 118431)
        self.assertEqual(row["shared_clean"], 4084)
        self.assertEqual(row["private_clean"], 118248)

    def test_sample_total_row(self):
        t = mem_mod.parse_mem_table(SAMPLE_HIDUMPER_MEM)
        row = t["Total"]
        self.assertEqual(row["pss_total"], 888498)
        self.assertEqual(row["heap_alloc"], 526217)
        self.assertEqual(mem_mod.total_pss_for_report_row(row), 888498)

    def test_stops_at_native_heap_subsection(self):
        t = mem_mod.parse_mem_table(SAMPLE_HIDUMPER_MEM)
        self.assertNotIn("jemalloc", str(t))
        self.assertNotIn("meta:", t)

    def test_legacy_single_line_header_with_kB(self):
        text = """
Pss Shared Shared Private Private Swap SwapPss Heap Heap Heap Total ( kB )
     Clean Dirty Clean Dirty Total Total Size Alloc Free
( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB )
----------------------------------------------------------------------
GL 100 0 0 0 100 0 0 0 0 0
Total 100 0 0 0 100 0 0 0 0 0
native heap: x: 1 0 0 0 0 0 0 0 0 0
"""
        t = mem_mod.parse_mem_table(text)
        self.assertEqual(t["GL"]["pss_total"], 100)
        self.assertEqual(t["Total"]["pss_total"], 100)


# 固件常见：表头、(kB)、长横线与首行数据粘在同一物理行
SAMPLE_GLUED_HEADER = (
    "-------------------------------[memory]------------------------------- "
    "Pss Shared Shared Private Private Swap SwapPss Heap Heap Heap Total "
    "Clean Dirty Clean Dirty Total Total Size Alloc Free "
    "( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) ( kB ) "
    "------------------------------------------------------------------------------------------------------------------------------------------------------ "
    "GL 12855 0 0 0 12855 0 0 0 0 0\n"
    "Total 888498 237400 26904 764056 75191 1888 1888 569864 526217 5862\n"
    "native heap: jemalloc meta: 6147 400 0 6128 0 0 0 0 0 0\n"
)


class TestExpandGluedMemLines(unittest.TestCase):
    def test_inserts_newline_before_gl_after_dashes(self):
        t = mem_mod._expand_glued_mem_lines(SAMPLE_GLUED_HEADER)
        self.assertIn("\nGL 12855", t)
        self.assertTrue(any(l.strip().startswith("GL ") for l in t.splitlines()))


class TestParseMemDump(unittest.TestCase):
    def test_has_pss_and_raw(self):
        d = mem_mod.parse_mem_dump(SAMPLE_HIDUMPER_MEM)
        self.assertIn("table", d)
        self.assertIn("raw", d)
        self.assertEqual(d["table"], mem_mod.parse_mem_table(SAMPLE_HIDUMPER_MEM))
        self.assertEqual(d["table"]["GL"]["pss_total"], 12855)
        self.assertGreater(len(d["raw"]), 5)

    def test_glued_header_still_parses_gl_and_total(self):
        t = mem_mod.parse_mem_table(SAMPLE_GLUED_HEADER)
        self.assertEqual(t["GL"]["pss_total"], 12855)
        self.assertEqual(t["Total"]["pss_total"], 888498)

class TestTableFromRowData(unittest.TestCase):
    def test_reads_table(self):
        data = {"table": {"Total": {"pss_total": 1}}}
        m = mem_mod.table_from_row_data(data)
        self.assertEqual(m["Total"]["pss_total"], 1)


class TestNumbersToMemFeatures(unittest.TestCase):
    def test_eleven_numbers_uses_first_ten_only(self):
        d = mem_mod._numbers_to_mem_features([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 99])
        self.assertEqual(d["pss_total"], 1)
        self.assertEqual(d["heap_free"], 10)
        self.assertEqual(len(d), 10)
        self.assertNotIn("row_total", d)

    def test_wrong_length_returns_none(self):
        self.assertIsNone(mem_mod._numbers_to_mem_features([1, 2, 3]))
        self.assertIsNone(mem_mod._numbers_to_mem_features([]))


class TestSplitMemTableRow(unittest.TestCase):
    def test_name_and_nums(self):
        n, nums = mem_mod._split_mem_table_row(
            "ark ts heap 118431 4084 0 118248 0 0 0 0 0 0"
        )
        self.assertEqual(n, "ark ts heap")
        self.assertEqual(len(nums), 10)

    def test_non_digit_in_tail_fails(self):
        self.assertEqual(mem_mod._split_mem_table_row("GL 1 x 0"), (None, None))


class TestCalcSlope(unittest.TestCase):
    def test_linear(self):
        y = [10, 12, 14, 16]
        self.assertAlmostEqual(mem_mod.calc_slope(y), 2.0)

    def test_flat(self):
        self.assertEqual(mem_mod.calc_slope([5, 5, 5]), 0.0)

    def test_single_point_den_zero(self):
        self.assertEqual(mem_mod.calc_slope([42]), 0.0)


class TestReport(unittest.TestCase):
    def test_report_status_from_slope(self):
        self.assertEqual(mem_mod.report_status_from_slope(0.0), "OK")
        self.assertEqual(mem_mod.report_status_from_slope(0.49), "OK")
        self.assertEqual(mem_mod.report_status_from_slope(0.5), "WARN")
        self.assertEqual(mem_mod.report_status_from_slope(1.9), "WARN")
        self.assertEqual(mem_mod.report_status_from_slope(2.0), "LEAK")

    def test_collect_report_rows_new_format(self):
        data = [
            {
                "time": "t1",
                "label": "a",
                "data": {
                    "table": {
                        "Total": {"pss_total": 100, "shared_clean": 0},
                        "GL": {"pss_total": 1},
                    }
                },
            },
            {
                "time": "t2",
                "label": "b",
                "data": {"table": {"GL": {"pss_total": 2}}},
            },
            {
                "time": "t3",
                "label": "c",
                "data": {"table": {"Total": {"pss_total": 110}}},
            },
        ]
        filtered, totals = mem_mod.collect_report_rows(data)
        self.assertEqual(totals, [100, 110])
        self.assertEqual(len(filtered), 2)
        self.assertEqual(filtered[0]["pss_total"], 100)

    def test_collect_report_rows_legacy_scalar_total(self):
        data = [
            {"time": "t1", "label": "a", "data": {"table": {"Total": 100}}},
            {"time": "t2", "label": "b", "data": {"table": {"Total": 102}}},
        ]
        filtered, totals = mem_mod.collect_report_rows(data)
        self.assertEqual(totals, [100, 102])

    def test_render_mem_report_html(self):
        filtered = [
            {
                "time": "2026-01-01 00:00:00",
                "label": "grab",
                "pss_total": 888498,
                "data": {
                    "table": {
                        "Total": {"pss_total": 888498},
                        "GL": {"pss_total": 12855},
                    }
                },
            }
        ]
        html = mem_mod.render_mem_report_html("OK", -0.1, [888400, 888498], filtered)
        self.assertIn("888498", html)
        self.assertIn("Memory Report", html)
        self.assertIn('class="ok"', html)
        self.assertIn("grab", html)
        self.assertIn("GL", html)
        self.assertIn("Total", html)
        # 新增：仅复制两列按钮 + 对应 textarea
        self.assertIn("仅复制 pss_total / swappss_total", html)
        self.assertIn('data-copy-target="tsv-pss-0"', html)
        self.assertIn('<textarea id="tsv-pss-0"', html)

    def test_render_mem_report_html_pss_only_tsv(self):
        # 模拟一个采样，确保 “仅两列 TSV” 的内容只包含 module/pss_total/swappss_total
        filtered = [
            {
                "time": "t",
                "label": "l",
                "pss_total": 3,
                "data": {
                    "table": {
                        "Total": {"pss_total": 3, "swappss_total": 9},
                        "GL": {"pss_total": 1, "swappss_total": 0},
                    }
                },
            }
        ]
        html = mem_mod.render_mem_report_html("OK", 0.0, [3, 3], filtered)
        start = html.find('<textarea id="tsv-pss-0"')
        self.assertNotEqual(start, -1)
        start = html.find(">", start)
        end = html.find("</textarea>", start)
        self.assertNotEqual(end, -1)
        tsv = html[start + 1 : end]
        self.assertTrue(tsv.startswith("module\tpss_total\tswappss_total\n"))
        self.assertIn("GL\t1\t0", tsv)
        self.assertIn("Total\t3\t9", tsv)
        # 不应包含其他列
        self.assertNotIn("shared_clean", tsv)
        self.assertNotIn("private_dirty", tsv)

    def test_report_html_snapshot(self):
        # 用完整解析表，模拟两次采样（第二次在 Total/GL 上做小幅增量）
        table1 = mem_mod.parse_mem_table(SAMPLE_HIDUMPER_MEM)
        table2 = copy.deepcopy(table1)
        table2["Total"]["pss_total"] = table2["Total"]["pss_total"] + 2000
        table2["GL"]["pss_total"] = table2["GL"]["pss_total"] + 100

        filtered = [
            {
                "time": "2026-04-09 09:59:50",
                "label": "grab-1",
                "pss_total": table1["Total"]["pss_total"],
                "data": {"table": table1},
            },
            {
                "time": "2026-04-09 10:02:50",
                "label": "grab-2",
                "pss_total": table2["Total"]["pss_total"],
                "data": {"table": table2},
            },
        ]

        totals = [filtered[0]["pss_total"], filtered[1]["pss_total"]]
        slope = mem_mod.calc_slope(totals)
        status = mem_mod.report_status_from_slope(slope)
        got = mem_mod.render_mem_report_html(status, slope, totals, filtered)
        fixture = os.path.join(
            os.path.dirname(__file__), "fixtures", "report_example.html"
        )
        with open(fixture, encoding="utf-8") as f:
            want = f.read()
        self.assertEqual(got, want)

    def test_mem_report_writes_file(self):
        rows = [
            {
                "time": "t1",
                "label": "1",
                "data_json": json.dumps(
                    {
                        "table": {
                            "Total": {"pss_total": 100},
                            "GL": {"pss_total": 10},
                        },
                        "raw": [],
                    },
                    ensure_ascii=False,
                ),
            },
            {
                "time": "t2",
                "label": "2",
                "data_json": json.dumps(
                    {
                        "table": {
                            "Total": {"pss_total": 102},
                            "GL": {"pss_total": 11},
                        },
                        "raw": [],
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "mem_test.csv")
            with open(path, "w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=["time", "label", "data_json"])
                w.writeheader()
                for r in rows:
                    w.writerow(r)
            old_cwd = os.getcwd()
            try:
                os.chdir(tmp)
                with patch.object(mem_mod, "glob") as mock_glob:
                    mock_glob.glob.return_value = [path]
                    with patch.object(mem_mod, "now_str", return_value="fixed"):
                        mem_mod.mem_report()
                self.assertTrue(os.path.isfile("report_fixed.html"))
                with open("report_fixed.html", encoding="utf-8") as f:
                    content = f.read()
                self.assertIn("PSS Total Trend", content)
                self.assertIn("100", content)
            finally:
                os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
