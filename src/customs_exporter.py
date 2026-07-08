#!/usr/bin/env python3
"""Standalone China Customs page-export automation for macOS and Microsoft Edge."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse


STATE_VERSION = 1
DIRECTIONS = {"import": "1", "export": "0"}
COUNT_RE = re.compile(r"共查询到\s*([0-9,]+)\s*条数据")
PERIOD_RE = re.compile(
    r"起止时间\s*[:：]\s*(\d{4})年\s*(\d{1,2})月"
    r"(?:\s*[-－–—至到]\s*(?:(\d{4})年\s*)?(\d{1,2})月)?"
)
DEFAULT_DOWNLOAD_GLOB = "数据导出*.csv"
CSV_ENCODINGS = ("gb18030", "utf-8-sig", "utf-8", "gbk")
APPLESCRIPT_DIR = Path(__file__).with_name("applescript")
NAVIGATE_SCRIPT = APPLESCRIPT_DIR / "navigate_edge.applescript"
DOM_CLICK_SCRIPT = APPLESCRIPT_DIR / "click_dom.applescript"
READ_PAGE_SCRIPT = APPLESCRIPT_DIR / "read_page_text.applescript"
AGGREGATE_NUMERIC_FIELDS = {"第一数量", "第二数量", "美元"}
AGGREGATE_NOTE_FIELDS = {"备注"}


@dataclass(frozen=True)
class Settings:
    config_path: Path
    base_url: str
    output_dir: Path
    state_file: Path
    download_dir: Path
    download_glob: str
    click_script: Path
    click_method: str
    confirm_delay_seconds: float
    timeout_seconds: float
    download_timeout_seconds: float
    interval_seconds: float
    export_attempts: int
    max_records: int
    deduplicate: bool
    commodity_codes: list[str]
    queries: list[dict[str, Any]]
    fingerprint: str


def now_text() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_path(config_path: Path, value: str | Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (config_path.parent / path).resolve()


def read_commodity_codes(path: Path, year: int | None = None) -> list[str]:
    last_error: Exception | None = None
    for encoding in CSV_ENCODINGS:
        try:
            with path.open("r", encoding=encoding, newline="") as handle:
                reader = csv.DictReader(handle)
                if not reader.fieldnames:
                    raise ValueError("Commodity CSV has no header.")
                code_columns = ("商品编码", "commodity_code", "code", "HS编码", "HS_CODE")
                code_column = next((name for name in code_columns if name in reader.fieldnames), None)
                if not code_column:
                    raise ValueError(f"Commodity CSV needs one of these columns: {code_columns}")
                codes: list[str] = []
                seen: set[str] = set()
                for row in reader:
                    code = (row.get(code_column) or "").strip()
                    row_year = (row.get("年份") or row.get("year") or "").strip()
                    if not code or (year is not None and row_year and row_year != str(year)):
                        continue
                    if code not in seen:
                        seen.add(code)
                        codes.append(code)
                if not codes:
                    raise ValueError(f"No commodity codes found in {path}")
                return codes
        except (UnicodeDecodeError, csv.Error, ValueError) as error:
            last_error = error
    raise ValueError(f"Could not read commodity codes from {path}: {last_error}")


def parse_numeric_cell(value: str) -> Decimal | None:
    text = value.strip().replace(",", "")
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def format_numeric_cell(value: Decimal | None) -> str:
    if value is None:
        return ""
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in {"", "-0"}:
        text = "0"
    sign = ""
    if text.startswith("-"):
        sign = "-"
        text = text[1:]
    integer, dot, fraction = text.partition(".")
    integer = f"{int(integer or '0'):,}"
    return f"{sign}{integer}{dot}{fraction}"


def validate_base_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname != "stats.customs.gov.cn":
        raise ValueError("base_url must point to http(s)://stats.customs.gov.cn")
    if not parsed.path.startswith("/queryData/"):
        raise ValueError("base_url must be a queryData result-page URL.")


def load_settings(config_path: Path) -> Settings:
    config_path = config_path.expanduser().resolve()
    payload = read_json(config_path)
    if not isinstance(payload, dict):
        raise ValueError("Configuration must be a JSON object.")
    base_url = str(payload.get("base_url") or "")
    validate_base_url(base_url)

    commodity_csv_value = payload.get("commodity_csv")
    if not commodity_csv_value:
        raise ValueError("commodity_csv is required.")
    commodity_csv = resolve_path(config_path, commodity_csv_value)
    commodity_year = payload.get("commodity_year")
    commodity_codes = read_commodity_codes(
        commodity_csv,
        int(commodity_year) if commodity_year is not None else None,
    )

    queries = payload.get("queries")
    if not isinstance(queries, list) or not queries:
        raise ValueError("queries must be a non-empty list.")
    names: set[str] = set()
    normalized_queries: list[dict[str, Any]] = []
    for raw in queries:
        if not isinstance(raw, dict):
            raise ValueError("Each query must be a JSON object.")
        name = str(raw.get("name") or "").strip()
        if not name or name in names:
            raise ValueError(f"Query name is missing or duplicated: {name!r}")
        names.add(name)
        direction = str(raw.get("direction") or "")
        if direction not in DIRECTIONS:
            raise ValueError(f"Query {name}: direction must be import or export.")
        start_month = int(raw.get("start_month", 1))
        end_month = int(raw.get("end_month", 12))
        if not 1 <= start_month <= end_month <= 12:
            raise ValueError(
                f"Query {name}: invalid month range {start_month}-{end_month}; "
                "expected 1 <= start_month <= end_month <= 12."
            )
        start_index = int(raw.get("start_index", 1))
        end_index = int(raw.get("end_index", len(commodity_codes)))
        batch_size = int(raw.get("batch_size", 100))
        if start_index < 1 or end_index < start_index or end_index > len(commodity_codes):
            raise ValueError(f"Query {name}: invalid commodity index range {start_index}-{end_index}.")
        if batch_size < 1:
            raise ValueError(f"Query {name}: batch_size must be positive.")
        normalized_queries.append(
            {
                "name": name,
                "direction": direction,
                "year": int(raw["year"]),
                "start_month": start_month,
                "end_month": end_month,
                "code_length": int(raw.get("code_length", 8)),
                "start_index": start_index,
                "end_index": end_index,
                "batch_size": batch_size,
            }
        )

    fingerprint_payload = {
        "base_url": base_url,
        "commodity_codes": commodity_codes,
        "queries": normalized_queries,
    }
    fingerprint = hashlib.sha256(
        json.dumps(fingerprint_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    output_dir = resolve_path(config_path, payload.get("output_dir", "output"))
    click_method = str(payload.get("click_method", "javascript"))
    if click_method not in {"javascript", "accessibility"}:
        raise ValueError("click_method must be javascript or accessibility.")
    return Settings(
        config_path=config_path,
        base_url=base_url,
        output_dir=output_dir,
        state_file=resolve_path(config_path, payload.get("state_file", "state.json")),
        download_dir=resolve_path(config_path, payload.get("download_dir", "~/Downloads")),
        download_glob=str(payload.get("download_glob", DEFAULT_DOWNLOAD_GLOB)),
        click_script=resolve_path(config_path, payload.get("click_script", "click_named.applescript")),
        click_method=click_method,
        confirm_delay_seconds=float(payload.get("confirm_delay_seconds", 0.5)),
        timeout_seconds=float(payload.get("timeout_seconds", 60)),
        download_timeout_seconds=float(payload.get("download_timeout_seconds", 120)),
        interval_seconds=float(payload.get("interval_seconds", 1.0)),
        export_attempts=int(payload.get("export_attempts", 2)),
        max_records=int(payload.get("max_records", 10_000)),
        deduplicate=bool(payload.get("deduplicate", False)),
        commodity_codes=commodity_codes,
        queries=normalized_queries,
        fingerprint=fingerprint,
    )


def build_query_url(base_url: str, query: dict[str, Any], codes: Iterable[str]) -> str:
    parsed = urlparse(base_url)
    pairs = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key != "pageSize"
    ]
    replacements = {
        "pageNum": "1",
        "iEType": DIRECTIONS[str(query["direction"])],
        "year": str(query["year"]),
        "startMonth": str(query["start_month"]),
        "endMonth": str(query["end_month"]),
        "codeLength": str(query["code_length"]),
        "outerValue1": ",".join(codes),
    }
    seen: set[str] = set()
    updated: list[tuple[str, str]] = []
    for key, value in pairs:
        if key in replacements:
            updated.append((key, replacements[key]))
            seen.add(key)
        else:
            updated.append((key, value))
    for key, value in replacements.items():
        if key not in seen:
            updated.append((key, value))
    query_string = urlencode(updated, doseq=True, quote_via=quote)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", query_string, ""))


def task_id(
    query_name: str,
    start_index: int,
    end_index: int,
    codes: list[str],
    start_month: int,
    end_month: int,
) -> str:
    digest = hashlib.sha1(
        (
            f"{query_name}|{start_index}|{end_index}|"
            f"{start_month}|{end_month}|{','.join(codes)}"
        ).encode("utf-8")
    ).hexdigest()[:10]
    return (
        f"{query_name}-{start_index}-{end_index}-"
        f"m{start_month:02d}-{end_month:02d}-{digest}"
    )


def new_task(
    query: dict[str, Any],
    codes: list[str],
    start_index: int,
    end_index: int,
    *,
    start_month: int | None = None,
    end_month: int | None = None,
) -> dict[str, Any]:
    start_month = int(query["start_month"] if start_month is None else start_month)
    end_month = int(query["end_month"] if end_month is None else end_month)
    return {
        "task_id": task_id(
            str(query["name"]),
            start_index,
            end_index,
            codes,
            start_month,
            end_month,
        ),
        "query_name": query["name"],
        "start_index": start_index,
        "end_index": end_index,
        "start_month": start_month,
        "end_month": end_month,
        "first_code": codes[0],
        "last_code": codes[-1],
        "codes": codes,
    }


def initialize_state(settings: Settings) -> dict[str, Any]:
    queue: list[dict[str, Any]] = []
    for query in settings.queries:
        batch_size = int(query["batch_size"])
        for start in range(int(query["start_index"]), int(query["end_index"]) + 1, batch_size):
            end = min(int(query["end_index"]), start + batch_size - 1)
            codes = settings.commodity_codes[start - 1 : end]
            queue.append(new_task(query, codes, start, end))
    return {
        "version": STATE_VERSION,
        "config_fingerprint": settings.fingerprint,
        "created_at": now_text(),
        "updated_at": now_text(),
        "queue": queue,
        "active": None,
        "completed": {},
        "failures": {},
        "merged": {},
    }


def load_state(settings: Settings) -> dict[str, Any]:
    if not settings.state_file.exists():
        state = initialize_state(settings)
        write_json(settings.state_file, state)
        return state
    state = read_json(settings.state_file)
    if state.get("version") != STATE_VERSION:
        raise ValueError("Unsupported state version. Archive the old state file and retry.")
    if state.get("config_fingerprint") != settings.fingerprint:
        raise ValueError(
            "Configuration or commodity codes changed. Archive/delete the state file before rerunning."
        )
    migrated = False
    for task in state.get("queue", []):
        query = query_by_name(settings, str(task["query_name"]))
        if "start_month" not in task:
            task["start_month"] = int(query["start_month"])
            migrated = True
        if "end_month" not in task:
            task["end_month"] = int(query["end_month"])
            migrated = True
    for receipt in state.get("completed", {}).values():
        query = query_by_name(settings, str(receipt["query_name"]))
        if "start_month" not in receipt:
            receipt["start_month"] = int(query["start_month"])
            migrated = True
        if "end_month" not in receipt:
            receipt["end_month"] = int(query["end_month"])
            migrated = True
    if migrated:
        save_state(settings, state)
    return state


def save_state(settings: Settings, state: dict[str, Any]) -> None:
    state["updated_at"] = now_text()
    write_json(settings.state_file, state)


def run(command: list[str], *, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, input=input_text, text=True, check=True, capture_output=True)


def edge_events(*scripts: str) -> None:
    command = ["osascript"]
    for script in scripts:
        command.extend(["-e", script])
    run(command)


def open_url(url: str) -> None:
    if not NAVIGATE_SCRIPT.is_file():
        raise FileNotFoundError(f"Edge navigation helper not found: {NAVIGATE_SCRIPT}")
    run(["osascript", str(NAVIGATE_SCRIPT), url])


def copy_page_text_with_keyboard() -> str:
    edge_events(
        'tell application "Microsoft Edge" to activate',
        'tell application "System Events" to keystroke "a" using command down',
        'tell application "System Events" to keystroke "c" using command down',
    )
    return run(["pbpaste"]).stdout


def read_page_text(settings: Settings) -> str:
    if settings.click_method == "javascript":
        if not READ_PAGE_SCRIPT.is_file():
            raise FileNotFoundError(f"Page text helper not found: {READ_PAGE_SCRIPT}")
        try:
            return run(["osascript", str(READ_PAGE_SCRIPT)]).stdout
        except subprocess.CalledProcessError as error:
            message = (error.stderr or error.stdout or str(error)).strip()
            raise RuntimeError(
                "Edge refused JavaScript page reading. Enable Edge menu: "
                "View/查看 -> Developer/开发人员 -> Allow JavaScript from Apple Events/"
                f"允许 Apple 事件中的 JavaScript. Details: {message}"
            ) from error
    return copy_page_text_with_keyboard()


def parse_count(text: str) -> int | None:
    match = COUNT_RE.search(text)
    return int(match.group(1).replace(",", "")) if match else None


def parse_periods(text: str) -> list[tuple[int, int, int]]:
    periods: list[tuple[int, int, int]] = []
    for year, start_month, end_year, end_month in PERIOD_RE.findall(text):
        start = int(start_month)
        if end_year and int(end_year) != int(year):
            continue
        periods.append((int(year), start, int(end_month) if end_month else start))
    return periods


def page_matches_task(
    text: str,
    task: dict[str, Any],
    query: dict[str, Any],
) -> tuple[bool, int | None]:
    count = parse_count(text)
    if count is None:
        return False, None
    expected_period = (
        int(query["year"]),
        int(task.get("start_month", query["start_month"])),
        int(task.get("end_month", query["end_month"])),
    )
    period_matches = expected_period in parse_periods(text)
    code_matches = count == 0 or str(task["first_code"]) in text
    return period_matches and code_matches, count


def wait_for_page(
    settings: Settings,
    task: dict[str, Any],
    query: dict[str, Any],
    timeout: float,
    interval: float,
) -> int:
    deadline = time.monotonic() + timeout
    last_text = ""
    while time.monotonic() < deadline:
        time.sleep(interval)
        last_text = read_page_text(settings)
        matched, count = page_matches_task(last_text, task, query)
        if matched and count is not None:
            return count
    snippet = " ".join(last_text[:600].split())
    expected_period = (
        int(query["year"]),
        int(task.get("start_month", query["start_month"])),
        int(task.get("end_month", query["end_month"])),
    )
    raise TimeoutError(
        "No usable result page appeared for "
        f"period={expected_period[0]}-{expected_period[1]:02d}..{expected_period[2]:02d} "
        f"code={task['first_code']}. Refresh the human verification in Edge and retry. "
        f"Observed periods={parse_periods(last_text)}. Last text: {snippet}"
    )


def click_named(click_script: Path, target_name: str) -> bool:
    try:
        run(["osascript", str(click_script), target_name])
        return True
    except subprocess.CalledProcessError:
        return False


def click_dom(target_name: str) -> bool:
    if not DOM_CLICK_SCRIPT.is_file():
        raise FileNotFoundError(f"DOM click helper not found: {DOM_CLICK_SCRIPT}")
    try:
        result = run(["osascript", str(DOM_CLICK_SCRIPT), target_name])
    except subprocess.CalledProcessError as error:
        message = (error.stderr or error.stdout or str(error)).strip()
        raise RuntimeError(
            "Edge refused JavaScript button automation. Enable Edge menu: "
            "View/查看 -> Developer/开发人员 -> Allow JavaScript from Apple Events/允许 Apple 事件中的 JavaScript. "
            f"Details: {message}"
        ) from error
    return result.stdout.strip() == "CLICKED"


def press_return() -> None:
    edge_events(
        'tell application "Microsoft Edge" to activate',
        'tell application "System Events" to key code 36',
    )


def trigger_export(settings: Settings) -> None:
    if settings.click_method == "javascript":
        if not click_dom("导出数据"):
            raise RuntimeError("Visible DOM control not found: 导出数据")
        time.sleep(settings.confirm_delay_seconds)
        if not click_dom("确定"):
            raise RuntimeError("Visible DOM control not found: 确定")
        return

    click_script = settings.click_script
    for _ in range(5):
        if click_named(click_script, "导出数据"):
            break
        time.sleep(0.2)
    else:
        raise RuntimeError("Could not click 导出数据.")
    for _ in range(20):
        time.sleep(0.1)
        if click_named(click_script, "确定"):
            return
        press_return()
    print("WARN: confirmation button was not found; Return fallback was used.", flush=True)


def snapshot_downloads(download_dir: Path, pattern: str) -> dict[str, float]:
    return {path.name: path.stat().st_mtime for path in download_dir.glob(pattern) if path.is_file()}


def stable_file(path: Path, delay: float = 0.3) -> bool:
    if not path.is_file():
        return False
    size = path.stat().st_size
    time.sleep(delay)
    return path.is_file() and size > 0 and path.stat().st_size == size


def wait_for_download(
    download_dir: Path,
    pattern: str,
    before: dict[str, float],
    clicked_at: float,
    timeout: float,
    interval: float,
) -> Path:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        candidates: list[Path] = []
        for path in download_dir.glob(pattern):
            if not path.is_file() or path.suffix.lower() != ".csv":
                continue
            modified = path.stat().st_mtime
            if (path.name not in before or modified > before[path.name]) and modified >= clicked_at - 5:
                candidates.append(path)
        if candidates:
            newest = max(candidates, key=lambda path: path.stat().st_mtime)
            if stable_file(newest):
                return newest
        time.sleep(interval)
    raise TimeoutError(f"No new CSV matching {pattern!r} appeared in {download_dir}.")


def inspect_csv(path: Path) -> tuple[int, str, list[str]]:
    last_error: Exception | None = None
    for encoding in CSV_ENCODINGS:
        try:
            with path.open("r", encoding=encoding, newline="") as handle:
                reader = csv.reader(handle)
                header = next(reader)
                if header and header[-1] == "":
                    header = header[:-1]
                if len(header) < 2:
                    raise ValueError("CSV header has fewer than two columns.")
                count = sum(1 for row in reader if any(cell.strip() for cell in row))
                return count, encoding, header
        except (UnicodeDecodeError, csv.Error, ValueError, StopIteration) as error:
            last_error = error
    raise ValueError(f"Could not read {path}: {last_error}")


def preserve_existing(path: Path, archive_dir: Path | None = None) -> None:
    if path.exists():
        archive_dir = archive_dir or path.parent
        archive_dir.mkdir(parents=True, exist_ok=True)
        backup = archive_dir / f"{path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        path.replace(backup)


def query_by_name(settings: Settings, name: str) -> dict[str, Any]:
    return next(query for query in settings.queries if query["name"] == name)


def query_for_task(query: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    effective = dict(query)
    effective["start_month"] = int(task.get("start_month", query["start_month"]))
    effective["end_month"] = int(task.get("end_month", query["end_month"]))
    return effective


def split_front_task(settings: Settings, state: dict[str, Any], task: dict[str, Any]) -> None:
    codes = list(task["codes"])
    query = query_by_name(settings, str(task["query_name"]))
    start_month = int(task.get("start_month", query["start_month"]))
    end_month = int(task.get("end_month", query["end_month"]))

    if len(codes) >= 2:
        middle = len(codes) // 2
        left_codes, right_codes = codes[:middle], codes[middle:]
        left_end = int(task["start_index"]) + len(left_codes) - 1
        children = [
            new_task(
                query,
                left_codes,
                int(task["start_index"]),
                left_end,
                start_month=start_month,
                end_month=end_month,
            ),
            new_task(
                query,
                right_codes,
                left_end + 1,
                int(task["end_index"]),
                start_month=start_month,
                end_month=end_month,
            ),
        ]
        split_description = (
            f"codes {children[0]['start_index']}-{children[0]['end_index']} and "
            f"{children[1]['start_index']}-{children[1]['end_index']}"
        )
    elif start_month < end_month:
        middle_month = (start_month + end_month) // 2
        children = [
            new_task(
                query,
                codes,
                int(task["start_index"]),
                int(task["end_index"]),
                start_month=start_month,
                end_month=middle_month,
            ),
            new_task(
                query,
                codes,
                int(task["start_index"]),
                int(task["end_index"]),
                start_month=middle_month + 1,
                end_month=end_month,
            ),
        ]
        split_description = (
            f"months {start_month:02d}-{middle_month:02d} and "
            f"{middle_month + 1:02d}-{end_month:02d}"
        )
    else:
        raise RuntimeError(
            f"A single commodity code {codes[0]} in {start_month:02d}/{query['year']} "
            f"still exceeds {settings.max_records} records. Split by another field."
        )

    state["queue"] = [*children, *state["queue"][1:]]
    state["active"] = None
    state["failures"].pop(str(task["task_id"]), None)
    save_state(settings, state)
    print(
        f"SPLIT {task['task_id']} -> {split_description}",
        flush=True,
    )


def export_task(settings: Settings, state: dict[str, Any], task: dict[str, Any]) -> None:
    query = query_by_name(settings, str(task["query_name"]))
    effective_query = query_for_task(query, task)
    url = build_query_url(settings.base_url, effective_query, task["codes"])
    print(
        f"OPEN {task['task_id']} codes={len(task['codes'])} "
        f"range={task['start_index']}-{task['end_index']} "
        f"months={effective_query['start_month']:02d}-{effective_query['end_month']:02d}",
        flush=True,
    )
    state["active"] = {"task_id": task["task_id"], "phase": "opening", "updated_at": now_text()}
    save_state(settings, state)
    open_url(url)
    record_count = wait_for_page(
        settings,
        task,
        effective_query,
        settings.timeout_seconds,
        settings.interval_seconds,
    )
    print(f"COUNT {task['task_id']} rows={record_count}", flush=True)
    state["active"] = {
        "task_id": task["task_id"],
        "phase": "page_loaded",
        "record_count": record_count,
        "updated_at": now_text(),
    }
    save_state(settings, state)
    if record_count > settings.max_records:
        split_front_task(settings, state, task)
        return

    if record_count == 0:
        state["completed"][task["task_id"]] = {
            **{
                key: task[key]
                for key in (
                    "task_id",
                    "query_name",
                    "start_index",
                    "end_index",
                    "start_month",
                    "end_month",
                    "first_code",
                    "last_code",
                )
            },
            "record_count": 0,
            "target_file": None,
            "encoding": None,
            "downloaded_at": now_text(),
            "url": url,
        }
        state["queue"] = state["queue"][1:]
        state["active"] = None
        save_state(settings, state)
        print(f"DONE {task['task_id']} rows=0 (no export needed)", flush=True)
        return

    raw_dir = settings.output_dir / "raw" / str(task["query_name"])
    raw_dir.mkdir(parents=True, exist_ok=True)
    target = raw_dir / f"{task['task_id']}.csv"
    downloaded: Path | None = None
    last_error: Exception | None = None
    for attempt in range(1, settings.export_attempts + 1):
        before = snapshot_downloads(settings.download_dir, settings.download_glob)
        clicked_at = time.time()
        state["active"] = {
            "task_id": task["task_id"],
            "phase": "exporting",
            "record_count": record_count,
            "attempt": attempt,
            "updated_at": now_text(),
        }
        save_state(settings, state)
        print(f"EXPORT {task['task_id']} attempt={attempt}/{settings.export_attempts}", flush=True)
        try:
            trigger_export(settings)
            downloaded = wait_for_download(
                settings.download_dir,
                settings.download_glob,
                before,
                clicked_at,
                settings.download_timeout_seconds,
                settings.interval_seconds,
            )
            break
        except (RuntimeError, TimeoutError, subprocess.CalledProcessError) as error:
            last_error = error
            if attempt < settings.export_attempts:
                open_url(url)
                wait_for_page(
                    settings,
                    task,
                    effective_query,
                    settings.timeout_seconds,
                    settings.interval_seconds,
                )
    if downloaded is None:
        raise RuntimeError(f"Export failed after retries: {last_error}")

    actual_count, encoding, header = inspect_csv(downloaded)
    preserve_existing(
        target,
        settings.output_dir / "archive" / "raw" / str(task["query_name"]),
    )
    shutil.copy2(downloaded, target)
    if actual_count != record_count:
        invalid = target.with_suffix(".csv.invalid")
        target.replace(invalid)
        raise ValueError(
            f"Row mismatch for {task['task_id']}: page={record_count}, csv={actual_count}; "
            f"preserved as {invalid}"
        )

    receipt = {
        **{
            key: task[key]
            for key in (
                "task_id",
                "query_name",
                "start_index",
                "end_index",
                "start_month",
                "end_month",
                "first_code",
                "last_code",
            )
        },
        "record_count": record_count,
        "raw_download": downloaded.name,
        "target_file": str(target),
        "encoding": encoding,
        "columns": len(header),
        "downloaded_at": now_text(),
        "url": url,
    }
    state["completed"][task["task_id"]] = receipt
    state["failures"].pop(task["task_id"], None)
    state["queue"] = state["queue"][1:]
    state["active"] = None
    save_state(settings, state)
    print(f"DONE {task['task_id']} rows={actual_count} file={target}", flush=True)


def merge_query(settings: Settings, state: dict[str, Any], query_name: str) -> dict[str, Any]:
    query = query_by_name(settings, query_name)
    receipts = sorted(
        (
            item
            for item in state["completed"].values()
            if item["query_name"] == query_name and item.get("target_file")
        ),
        key=lambda item: (
            int(item["start_index"]),
            int(item.get("start_month", query["start_month"])),
            int(item.get("end_month", query["end_month"])),
            int(item["end_index"]),
        ),
    )
    pending = [item for item in state["queue"] if item["query_name"] == query_name]
    if pending:
        raise RuntimeError(f"Query {query_name} still has {len(pending)} pending task(s).")
    final_dir = settings.output_dir / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    output = final_dir / f"{query_name}.csv"
    temporary = output.with_suffix(".csv.tmp")
    header_out: list[str] = []
    sources: list[tuple[dict[str, Any], list[str]]] = []
    for receipt in receipts:
        path = Path(receipt["target_file"])
        encoding = str(receipt["encoding"])
        with path.open("r", encoding=encoding, newline="") as input_handle:
            header = next(csv.reader(input_handle))
        while header and header[-1] == "":
            header = header[:-1]
        if not header:
            raise ValueError(f"Empty CSV header in {path}")
        if len(set(header)) != len(header):
            raise ValueError(f"Duplicate CSV header field in {path}: {header}")
        for field in header:
            if field not in header_out:
                header_out.append(field)
        sources.append((receipt, header))

    should_aggregate = any(
        int(receipt.get("start_month", query["start_month"])) != int(query["start_month"])
        or int(receipt.get("end_month", query["end_month"])) != int(query["end_month"])
        for receipt, _ in sources
    )
    numeric_fields = [field for field in header_out if field in AGGREGATE_NUMERIC_FIELDS]
    key_fields = [
        field
        for field in header_out
        if field not in AGGREGATE_NUMERIC_FIELDS and field not in AGGREGATE_NOTE_FIELDS
    ]

    rows_written = 0
    duplicates = 0
    seen: set[tuple[str, ...]] = set()
    with temporary.open("w", encoding="utf-8-sig", newline="") as output_handle:
        writer = csv.writer(output_handle)
        if header_out:
            writer.writerow(header_out)
        if should_aggregate and numeric_fields:
            aggregated: dict[
                tuple[str, ...],
                dict[str, dict[str, Any] | dict[str, Decimal | None] | set[str]],
            ] = {}
            source_rows = 0
            for receipt, source_header in sources:
                path = Path(receipt["target_file"])
                encoding = str(receipt["encoding"])
                with path.open("r", encoding=encoding, newline="") as input_handle:
                    reader = csv.reader(input_handle)
                    next(reader)
                    for row in reader:
                        if not any(cell.strip() for cell in row):
                            continue
                        while len(row) > len(source_header) and row[-1] == "":
                            row = row[:-1]
                        if len(row) != len(source_header):
                            raise ValueError(
                                f"Bad column count in {path}: {len(row)} vs {len(source_header)}"
                            )
                        source_rows += 1
                        values = dict(zip(source_header, row))
                        key = tuple(values.get(field, "") for field in key_fields)
                        if key not in aggregated:
                            aggregated[key] = {
                                "values": {field: values.get(field, "") for field in header_out},
                                "numbers": {field: None for field in numeric_fields},
                                "bad_numeric_fields": set(),
                            }
                        entry = aggregated[key]
                        stored_values = entry["values"]
                        numbers = entry["numbers"]
                        bad_numeric_fields = entry["bad_numeric_fields"]
                        assert isinstance(stored_values, dict)
                        assert isinstance(numbers, dict)
                        assert isinstance(bad_numeric_fields, set)
                        for field in AGGREGATE_NOTE_FIELDS:
                            incoming = values.get(field, "").strip()
                            current = str(stored_values.get(field, "")).strip()
                            if incoming and not current:
                                stored_values[field] = incoming
                        for field in numeric_fields:
                            incoming_text = values.get(field, "")
                            parsed = parse_numeric_cell(incoming_text)
                            if parsed is None:
                                if incoming_text.strip():
                                    bad_numeric_fields.add(field)
                                    if not str(stored_values.get(field, "")).strip():
                                        stored_values[field] = incoming_text
                                continue
                            current = numbers.get(field)
                            numbers[field] = parsed if current is None else current + parsed
            for entry in aggregated.values():
                stored_values = entry["values"]
                numbers = entry["numbers"]
                bad_numeric_fields = entry["bad_numeric_fields"]
                assert isinstance(stored_values, dict)
                assert isinstance(numbers, dict)
                assert isinstance(bad_numeric_fields, set)
                for field in numeric_fields:
                    if field not in bad_numeric_fields:
                        stored_values[field] = format_numeric_cell(numbers.get(field))
                writer.writerow([str(stored_values.get(field, "")) for field in header_out])
                rows_written += 1
            duplicates = source_rows - rows_written
        else:
            for receipt, source_header in sources:
                path = Path(receipt["target_file"])
                encoding = str(receipt["encoding"])
                with path.open("r", encoding=encoding, newline="") as input_handle:
                    reader = csv.reader(input_handle)
                    next(reader)
                    for row in reader:
                        if not any(cell.strip() for cell in row):
                            continue
                        while len(row) > len(source_header) and row[-1] == "":
                            row = row[:-1]
                        if len(row) != len(source_header):
                            raise ValueError(
                                f"Bad column count in {path}: {len(row)} vs {len(source_header)}"
                            )
                        values = dict(zip(source_header, row))
                        output_row = [values.get(field, "") for field in header_out]
                        if settings.deduplicate:
                            key = tuple(output_row)
                            if key in seen:
                                duplicates += 1
                                continue
                            seen.add(key)
                        writer.writerow(output_row)
                        rows_written += 1
    preserve_existing(output, settings.output_dir / "archive" / "final")
    temporary.replace(output)
    expected = sum(
        int(item["record_count"])
        for item in state["completed"].values()
        if item["query_name"] == query_name
    )
    if not should_aggregate and not settings.deduplicate and rows_written != expected:
        raise ValueError(f"Merged row mismatch for {query_name}: expected={expected}, actual={rows_written}")
    result = {
        "query_name": query_name,
        "output": str(output),
        "source_files": len(receipts),
        "source_rows": expected,
        "rows_written": rows_written,
        "duplicates_skipped": duplicates,
        "aggregated": should_aggregate,
        "merged_at": now_text(),
    }
    state["merged"][query_name] = result
    save_state(settings, state)
    print(f"MERGED {query_name} rows={rows_written} file={output}", flush=True)
    return result


def command_dry_run(settings: Settings, args: argparse.Namespace) -> int:
    state = initialize_state(settings)
    print(f"queries={len(settings.queries)} tasks={len(state['queue'])} codes={len(settings.commodity_codes)}")
    for task in state["queue"][: args.show]:
        query = query_by_name(settings, task["query_name"])
        effective_query = query_for_task(query, task)
        print(
            f"\n[{task['task_id']}]\n"
            f"{build_query_url(settings.base_url, effective_query, task['codes'])}"
        )
    return 0


def command_run(settings: Settings, args: argparse.Namespace) -> int:
    if sys.platform != "darwin":
        raise RuntimeError("UI export mode currently requires macOS.")
    if not settings.click_script.is_file():
        raise FileNotFoundError(settings.click_script)
    if not settings.download_dir.is_dir():
        raise FileNotFoundError(settings.download_dir)
    state = load_state(settings)
    processed = 0
    while state["queue"] and (args.limit is None or processed < args.limit):
        task = state["queue"][0]
        try:
            before_completed = len(state["completed"])
            export_task(settings, state, task)
            if len(state["completed"]) > before_completed:
                processed += 1
        except KeyboardInterrupt:
            print("Interrupted; state was preserved.", flush=True)
            return 130
        except Exception as error:
            state["failures"][task["task_id"]] = {
                "error": str(error),
                "failed_at": now_text(),
            }
            state["active"] = {
                "task_id": task["task_id"],
                "phase": "failed",
                "error": str(error),
                "updated_at": now_text(),
            }
            save_state(settings, state)
            raise

    if not state["queue"]:
        for query in settings.queries:
            merge_query(settings, state, str(query["name"]))
    command_status(settings, args)
    return 0


def command_merge(settings: Settings, args: argparse.Namespace) -> int:
    state = load_state(settings)
    names = [args.query] if args.query else [str(query["name"]) for query in settings.queries]
    for name in names:
        merge_query(settings, state, name)
    return 0


def command_status(settings: Settings, args: argparse.Namespace) -> int:
    if not settings.state_file.exists():
        print("status=not_started")
        return 0
    state = read_json(settings.state_file)
    print(f"state={settings.state_file}")
    print(f"updated_at={state.get('updated_at', '')}")
    print(f"pending={len(state.get('queue', []))}")
    print(f"completed={len(state.get('completed', {}))}")
    print(f"failures={len(state.get('failures', {}))}")
    active = state.get("active")
    if active:
        print(f"active={active.get('task_id')} phase={active.get('phase')}")
    for name, result in state.get("merged", {}).items():
        print(f"merged[{name}]={result.get('rows_written')} rows -> {result.get('output')}")
    failures = list(state.get("failures", {}).items())
    for task, failure in failures[-5:]:
        print(f"failure[{task}]={failure.get('error')}")
    return 0


def command_reset(settings: Settings, args: argparse.Namespace) -> int:
    if not settings.state_file.exists():
        print("No state file exists.")
        return 0
    archive_dir = settings.state_file.parent / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    backup = archive_dir / (
        settings.state_file.name + f".bak-{time.strftime('%Y%m%d-%H%M%S')}"
    )
    settings.state_file.replace(backup)
    print(f"Archived state to {backup}")
    return 0


def command_doctor(settings: Settings, args: argparse.Namespace) -> int:
    checks = {
        "platform_is_macos": sys.platform == "darwin",
        "edge_installed": Path("/Applications/Microsoft Edge.app").exists(),
        "download_dir_exists": settings.download_dir.is_dir(),
        "click_script_exists": settings.click_script.is_file(),
        "navigate_script_exists": NAVIGATE_SCRIPT.is_file(),
        "dom_click_script_exists": DOM_CLICK_SCRIPT.is_file(),
        "read_page_script_exists": READ_PAGE_SCRIPT.is_file(),
        "osascript_available": shutil.which("osascript") is not None,
        "pbcopy_available": shutil.which("pbcopy") is not None,
        "pbpaste_available": shutil.which("pbpaste") is not None,
        "queries_configured": bool(settings.queries),
        "commodity_codes_loaded": bool(settings.commodity_codes),
    }
    for name, passed in checks.items():
        print(f"{'OK' if passed else 'FAIL'} {name}")
    print(f"codes={len(settings.commodity_codes)} queries={len(settings.queries)}")
    if not all(checks.values()):
        return 1
    print("NOTE accessibility permission must be confirmed during the first real run.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config/config.json"))
    subparsers = parser.add_subparsers(dest="command", required=True)
    dry = subparsers.add_parser("dry-run", help="Build URLs without opening Edge.")
    dry.add_argument("--show", type=int, default=3)
    dry.set_defaults(func=command_dry_run)
    run_parser = subparsers.add_parser("run", help="Run or resume page-button exports.")
    run_parser.add_argument("--limit", type=int)
    run_parser.set_defaults(func=command_run)
    status = subparsers.add_parser("status", help="Show persisted progress.")
    status.set_defaults(func=command_status)
    doctor = subparsers.add_parser("doctor", help="Check local runtime prerequisites.")
    doctor.set_defaults(func=command_doctor)
    merge = subparsers.add_parser("merge", help="Merge completed raw CSV files.")
    merge.add_argument("--query")
    merge.set_defaults(func=command_merge)
    reset = subparsers.add_parser("reset", help="Archive state so a job can start over.")
    reset.set_defaults(func=command_reset)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.config)
        return int(args.func(settings, args))
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
