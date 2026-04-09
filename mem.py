#!/usr/bin/env python3
"""
OpenHarmony / OHOS memory sampling CLI: hdc + hidumper mem, CSV log, HTML report.

打包为 exe (PyInstaller 示例):
  pyinstaller --onefile --console mem.py
运行目录需能写 CSV/HTML；hdc 须在 PATH 中。
环境变量 OHOS_MEM_PID 可覆盖默认进程名。
MEM_WAIT_QUIET=1 时等待阶段不打印进度（仅 sleep）。
"""

from __future__ import annotations

import argparse
import csv
import glob
import html
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple, Union

DEFAULT_PID_NAME = "com.ohos.sceneboard"


def now_str() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def run(cmd: str) -> str:
    print(f"\n[CMD] {cmd}")
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if r.stdout:
        print(r.stdout.strip())
    if r.stderr:
        print(r.stderr.strip())
    return r.stdout or ""


def get_pid(package: Optional[str] = None) -> str:
    name = (package or "").strip() or os.environ.get("OHOS_MEM_PID") or DEFAULT_PID_NAME
    out = run(f"hdc shell pidof {name}")
    return out.strip()


def _is_pss_separator_line(line: str) -> bool:
    s = line.strip()
    return len(s) >= 5 and set(s) == {"-"}


def _expand_glued_mem_lines(text: str) -> str:
    return re.sub(r"(-{15,})\s+(?=[A-Za-z._])", r"\1\n", text)


MEM_TABLE_FEATURE_KEYS = (
    "pss",
    "shared_clean",
    "shared_dirty",
    "private_clean",
    "private_dirty",
    "swap_total",
    "swappss_total",
    "heap_size",
    "heap_alloc",
    "heap_free",
)


def _split_mem_table_row(line: str) -> Tuple[Optional[str], Optional[List[int]]]:
    parts = line.split()
    if len(parts) < 2:
        return None, None
    i = 0
    while i < len(parts) and not parts[i].isdigit():
        i += 1
    if i == 0 or i >= len(parts):
        return None, None
    name = " ".join(parts[:i])
    nums = []
    for p in parts[i:]:
        if not p.isdigit():
            return None, None
        nums.append(int(p))
    return name, nums


def _numbers_to_mem_features(nums: List[int]) -> Optional[Dict[str, int]]:
    if len(nums) == 10:
        return dict(zip(MEM_TABLE_FEATURE_KEYS, nums))
    if len(nums) == 11:
        return dict(zip(MEM_TABLE_FEATURE_KEYS, nums[:10]))
    return None


def parse_mem_table(text: str) -> Dict[str, Dict[str, int]]:
    result: Dict[str, Dict[str, int]] = {}
    text = _expand_glued_mem_lines(text)
    in_table = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if not in_table:
            if "Pss" in stripped and "Shared" in stripped:
                in_table = True
            continue
        if "native heap:" in stripped:
            break
        if _is_pss_separator_line(stripped):
            continue
        name, nums = _split_mem_table_row(stripped)
        if name is None or not nums:
            continue
        feats = _numbers_to_mem_features(nums)
        if feats is not None:
            result[name] = feats
    return result


def parse_pss_table(text: str) -> Dict[str, Dict[str, int]]:
    return parse_mem_table(text)


def parse_mem_dump(text: str) -> Dict[str, Any]:
    return {
        "pss": parse_mem_table(text),
        "raw": text.splitlines(),
    }


def pss_map_from_row_data(data: Dict[str, Any]) -> Dict[str, Any]:
    m = data.get("pss")
    if m is not None:
        return m
    return data.get("memory") or {}


def total_pss_for_report_row(
    total_entry: Union[None, int, float, Dict[str, Any]],
) -> Optional[int]:
    if total_entry is None:
        return None
    if isinstance(total_entry, dict):
        v = total_entry.get("pss")
        return int(v) if v is not None else None
    if isinstance(total_entry, (int, float)):
        return int(total_entry)
    return None


def write_csv(label: str, output: str) -> str:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    path = f"mem_{now_str()}.csv"
    new = not os.path.exists(path)
    parsed = parse_mem_dump(output)
    with open(path, "a", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        if new:
            writer.writerow(["time", "label", "data_json"])
        writer.writerow([ts, label, json.dumps(parsed, ensure_ascii=False)])
    print(f"[CSV] {path}")
    return path


def mem_grab(label: str = "grab", *, package: Optional[str] = None) -> int:
    pid = get_pid(package)
    if not pid:
        print("[ERROR] no pid")
        return 1
    out = run(f'hdc shell "hidumper --mem {pid}"')
    write_csv(label, out)
    return 0


def mem_gc(*, package: Optional[str] = None) -> int:
    pid = get_pid(package)
    if not pid:
        print("[ERROR] no pid")
        return 1
    run(f'hdc shell "hidumper --mem-jsheap {pid} --gc"')
    return 0


def mem_reboot() -> int:
    run("hdc shell reboot")
    return 0


def mem_light() -> int:
    run("hdc shell power-shell timeout -o 60000000")
    return 0


def _wait_quiet() -> bool:
    return os.environ.get("MEM_WAIT_QUIET", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _fmt_mmss(seconds: float) -> str:
    s = max(0, int(seconds + 0.5))
    m, s = divmod(s, 60)
    return f"{m:02d}:{s:02d}"


def wait_with_progress(total_seconds: float, *, label: str = "等待") -> None:
    """
    带时间与剩余提示的等待（缓解长等待焦虑）。
    设置环境变量 MEM_WAIT_QUIET=1 则等同 time.sleep，无输出。
    """
    if total_seconds <= 0:
        return
    if _wait_quiet():
        time.sleep(total_seconds)
        return

    start = datetime.now()
    eta = start + timedelta(seconds=total_seconds)
    # 长等少刷行：>=2min 每 15s；>=30s 每 5s；否则每秒
    interval = 15.0 if total_seconds >= 120 else (5.0 if total_seconds >= 30 else 1.0)

    print(
        f"[{label}] 开始 {start.strftime('%H:%M:%S')} | "
        f"需等待 {_fmt_mmss(total_seconds)} | 预计 {eta.strftime('%H:%M:%S')} 结束"
    )
    sys.stdout.flush()

    deadline = time.monotonic() + total_seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sleep_chunk = min(interval, remaining)
        time.sleep(sleep_chunk)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        print(f"[{label}] 剩余 {_fmt_mmss(remaining)}")
        sys.stdout.flush()

    done = datetime.now()
    print(f"[{label}] 已完成 ({done.strftime('%H:%M:%S')})")
    sys.stdout.flush()


def wait_minutes(minutes: float, *, label: str = "等待") -> None:
    wait_with_progress(minutes * 60, label=label)


def mem_pipeline(*, package: Optional[str] = None) -> int:
    print("\n===== PIPELINE START =====")
    mem_light()
    mem_reboot()
    wait_minutes(5, label="重启后等待（设备启动）")
    mem_gc(package=package)
    wait_with_progress(10, label="GC 后等待（稳定采样）")
    mem_grab("before", package=package)
    for i in range(1, 5):
        input(f"👉 使用功能5次后回车 ({i})")
        mem_grab(str(i), package=package)
    input("👉 回到桌面后回车")
    wait_minutes(2, label="回桌后等待")
    mem_grab("stop", package=package)
    mem_gc(package=package)
    mem_grab("gc", package=package)
    print("\n===== PIPELINE END =====")
    return 0


def load_csv() -> List[Dict[str, Any]]:
    files = sorted(glob.glob("mem_*.csv"))
    data: List[Dict[str, Any]] = []
    for path in files:
        with open(path, encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                row["data"] = json.loads(row["data_json"])
                data.append(row)
    return data


def calc_slope(y: List[Union[int, float]]) -> float:
    x = list(range(len(y)))
    n = len(x)
    if n == 0:
        return 0.0
    sum_x = sum(x)
    sum_y = sum(y)
    sum_xy = sum(i * j for i, j in zip(x, y))
    sum_x2 = sum(i * i for i in x)
    den = n * sum_x2 - sum_x * sum_x
    if den == 0:
        return 0.0
    return (n * sum_xy - sum_x * sum_y) / den


def report_status_from_slope(slope: float) -> str:
    if slope < 0.5:
        return "OK"
    if slope < 2:
        return "WARN"
    return "LEAK"


def collect_report_rows(
    data: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[int]]:
    filtered: List[Dict[str, Any]] = []
    pss_total: List[int] = []
    for row in data:
        mem_map = pss_map_from_row_data(row["data"])
        raw = mem_map.get("Total")
        if raw is None:
            raw = mem_map.get("total")
        total = total_pss_for_report_row(raw)
        if total is not None:
            row["pss_total"] = total
            filtered.append(row)
            pss_total.append(total)
    return filtered, pss_total


def render_mem_report_html(
    status: str, slope: float, pss_total: List[int], filtered: List[Dict[str, Any]]
) -> str:
    status_class = status.lower()
    pss_rows = ""
    detail_rows = ""
    for r in filtered:
        mem_map = pss_map_from_row_data(r["data"])
        pss_rows += f"""
<tr>
<td>{html.escape(str(r['time']))}</td>
<td>{html.escape(str(r['label']))}</td>
<td>{html.escape(str(r.get('pss_total', '')))}</td>
</tr>
"""
        detail_rows += f"""
<tr>
<td>{html.escape(str(r['time']))}</td>
<td><pre>{html.escape(json.dumps(mem_map, ensure_ascii=False, indent=2))}</pre></td>
</tr>
"""
    trend = html.escape(repr(pss_total))
    return f"""
<html>
<head>
<meta charset="utf-8"/>
<title>Memory Report</title>
<style>
body {{ font-family: Arial; padding: 20px; }}
table {{ border-collapse: collapse; width: 100%; margin-bottom: 30px; }}
td,th {{ border: 1px solid #ddd; padding: 6px; user-select: text; vertical-align: top; }}
pre {{ white-space: pre-wrap; user-select: text; }}
.ok {{ color: green; }}
.warn {{ color: orange; }}
.leak {{ color: red; }}
</style>
</head>
<body>
<h1>Memory Report</h1>
<h2>Status: <span class="{status_class}">{html.escape(status)}</span></h2>
<p>Slope: {slope:.4f}</p>
<h2>PSS Total Trend</h2>
<pre>{trend}</pre>
<h2>PSS Table</h2>
<table>
<tr><th>time</th><th>label</th><th>total_pss</th></tr>
{pss_rows}
</table>
<h2>PSS Detail (per module)</h2>
<table>
<tr><th>time</th><th>detail</th></tr>
{detail_rows}
</table>
</body>
</html>
"""


def mem_report() -> int:
    data = load_csv()
    if not data:
        print("[ERROR] no csv")
        return 1
    filtered, pss_total = collect_report_rows(data)
    if len(pss_total) < 2:
        print("[REPORT] not enough data")
        return 1
    slope = calc_slope(pss_total)
    status = report_status_from_slope(slope)
    html_out = render_mem_report_html(status, slope, pss_total, filtered)
    out = f"report_{now_str()}.html"
    with open(out, "w", encoding="utf-8") as f:
        f.write(html_out)
    print(f"[REPORT] {out}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=os.path.basename(sys.argv[0]) if sys.argv else "mem",
        description=(__doc__ or "").strip().split("\n\n")[0],
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--pid",
        metavar="NAME",
        default=os.environ.get("OHOS_MEM_PID") or DEFAULT_PID_NAME,
        help="hdc pidof 进程名（也可用环境变量 OHOS_MEM_PID）",
    )
    parser.epilog = (
        "示例: mem.py --pid com.example.app grab before\n"
        "说明: --pid 必须写在子命令前面（如 mem.py --pid PKG grab）。"
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p_grab = sub.add_parser("grab", help="hidumper --mem 写入 mem_*.csv")
    p_grab.add_argument(
        "label",
        nargs="?",
        default="grab",
        help="CSV 中的采样标签",
    )

    sub.add_parser("gc", help="hidumper --mem-jsheap --gc")
    sub.add_parser("reboot", help="hdc shell reboot")
    sub.add_parser("light", help="延长熄屏时间")
    sub.add_parser("report", help="从 mem_*.csv 生成 report_*.html")
    sub.add_parser("pipeline", help="亮屏 → 重启 → 等待 → 交互采样流程")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    package = args.pid

    cmd = args.command
    if cmd == "grab":
        return mem_grab(args.label, package=package)
    if cmd == "gc":
        return mem_gc(package=package)
    if cmd == "reboot":
        return mem_reboot()
    if cmd == "light":
        return mem_light()
    if cmd == "pipeline":
        return mem_pipeline(package=package)
    if cmd == "report":
        return mem_report()
    raise RuntimeError(f"unhandled command: {cmd!r}")


if __name__ == "__main__":
    raise SystemExit(main())
