#!/usr/bin/env python3
"""
q3-clickup-timesheet
- Lấy time entries từ ClickUp (theo folder)
- Ghi chi tiết + tổng hợp lên Google Sheet
- Dùng cho GitHub Actions (hoặc chạy local)

ENV bắt buộc (Secrets trong GitHub Actions):
  CLICKUP_TOKEN                 : Personal API Token (ClickUp)
  CLICKUP_TEAM_ID              : Team ID (ClickUp)
  CLICKUP_FOLDER_ID            : Folder ID (ClickUp)
  SHEET_ID                     : Google Sheet ID
  GOOGLE_SERVICE_ACCOUNT_JSON  : Nội dung JSON Service Account (nguyên văn)

ENV tuỳ chọn (Variables trong Actions hoặc local .env):
  TIMEZONE     : IANA timezone (default: Asia/Ho_Chi_Minh)
  RANGE_MODE   : {yesterday|last_24h|today|this_week}  default: yesterday
  SHEET_TAB    : tên tab ghi chi tiết                 default: TimeReport
  APPEND_MODE  : {true|false} append hay overwrite    default: false

Local dev: có thể dùng GOOGLE_SERVICE_ACCOUNT_JSON_FILE trỏ tới file .json
"""

import os
import sys
import json
import time
import logging
import datetime as dt
from typing import List, Dict, Any

import pytz
import requests
import pandas as pd

# Google Sheets
import gspread
from google.oauth2.service_account import Credentials

# Optional: load .env khi chạy local
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

CLICKUP_API = "https://api.clickup.com/api/v2"


# ---------- Helpers ----------
def _getenv(key: str, default: str = "") -> str:
    val = os.getenv(key)
    return val if val is not None and val != "" else default


def _require_env(keys: List[str]) -> None:
    missing = [k for k in keys if not _getenv(k)]
    if missing:
        logging.error(f"Thiếu ENV bắt buộc: {', '.join(missing)}")
        sys.exit(1)


def auth_headers() -> Dict[str, str]:
    return {"Authorization": _getenv("CLICKUP_TOKEN")}


def parse_time_range(tz_name: str, mode: str):
    """
    Trả về (start_ms, end_ms, start_local, end_local)
    - start_ms/end_ms: epoch milliseconds UTC cho ClickUp API
    Hỗ trợ mode: yesterday | last_24h | today | this_week | last_month
    """
    tz = pytz.timezone(tz_name)
    now = dt.datetime.now(tz)

    if mode == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + dt.timedelta(days=1)

    elif mode == "last_24h":
        end = now
        start = end - dt.timedelta(hours=24)

    elif mode == "this_week":
        # tuần bắt đầu từ thứ 2
        start = (now - dt.timedelta(days=now.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        end = start + dt.timedelta(days=7)

    elif mode == "last_month":
        # Từ ngày 1 của tháng trước 00:00 → đến ngày 1 của tháng hiện tại 00:00
        first_of_this_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        # Lùi lại 1 ngày để vào tháng trước rồi set về ngày 1
        last_month_anchor = (first_of_this_month - dt.timedelta(days=1))
        start = last_month_anchor.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end = first_of_this_month

    else:
        # default: yesterday 00:00 → 00:00
        start = (now - dt.timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        end = start + dt.timedelta(days=1)

    start_utc = start.astimezone(pytz.utc)
    end_utc = end.astimezone(pytz.utc)
    return int(start_utc.timestamp() * 1000), int(end_utc.timestamp() * 1000), start, end

def ms_to_hours(ms: int) -> float:
    return round(ms / 1000.0 / 3600.0, 3)


# ---------- ClickUp fetch ----------
def get_lists_in_folder(folder_id: str) -> List[Dict[str, Any]]:
    url = f"{CLICKUP_API}/folder/{folder_id}/list"
    r = requests.get(url, headers=auth_headers(), timeout=60)
    r.raise_for_status()
    return r.json().get("lists", [])


def get_tasks_in_list(list_id: str) -> List[Dict[str, Any]]:
    tasks = []
    page = 0
    while True:
        url = f"{CLICKUP_API}/list/{list_id}/task"
        params = {"page": page, "subtasks": "true", "include_closed": "true"}
        r = requests.get(url, headers=auth_headers(), params=params, timeout=60)
        r.raise_for_status()
        batch = r.json().get("tasks", []) or []
        tasks.extend(batch)
        if not batch:
            break
        page += 1
    return tasks


def gather_folder_task_map(folder_id: str) -> Dict[str, Dict[str, Any]]:
    """
    Trả về map: task_id -> {task_id, task_name, list_id, list_name}
    """
    result = {}
    lists = get_lists_in_folder(folder_id)
    for lst in lists:
        list_id = str(lst["id"])
        list_name = lst.get("name", "")
        for t in get_tasks_in_list(list_id):
            tid = str(t["id"])
            result[tid] = {
                "task_id": tid,
                "task_name": t.get("name", ""),
                "list_id": list_id,
                "list_name": list_name,
            }
    logging.info(f"Đã thu thập {len(result)} task từ folder {folder_id}")
    return result


def get_team_time_entries(team_id: str, start_ms: int, end_ms: int) -> List[Dict[str, Any]]:
    url = f"{CLICKUP_API}/team/{team_id}/time_entries"
    params = {"start_date": start_ms, "end_date": end_ms}
    r = requests.get(url, headers=auth_headers(), params=params, timeout=90)
    r.raise_for_status()
    data = r.json()
    # ClickUp có thể trả "data" hoặc "time_entries"
    return data.get("data", []) or data.get("time_entries", []) or []


# ---------- Transform ----------
def build_detail_df(entries: List[Dict[str, Any]], task_map: Dict[str, Dict[str, Any]], tz_name: str) -> pd.DataFrame:
    tz = pytz.timezone(tz_name)
    rows = []

    for e in entries:
        task_id = str(
            (e.get("task") or {}).get("id")
            or e.get("task_id")
            or ""
        )
        if task_id not in task_map:
            continue  # chỉ giữ entries thuộc folder

        # duration có thể ở e["duration"] hoặc e["time"]
        dur_ms = int(e.get("duration") or e.get("time") or 0)
        if dur_ms <= 0:
            continue

        start_ms = int(e.get("start") or 0)
        user_obj = e.get("user") or e.get("assignee") or {}
        user_name = user_obj.get("username") or user_obj.get("name") or user_obj.get("email") or ""

        # convert về local time để đọc dễ
        ts_local = dt.datetime.fromtimestamp(start_ms / 1000.0, pytz.utc).astimezone(tz)

        rows.append({
            "Date": ts_local.strftime("%Y-%m-%d"),
            "Local Time": ts_local.strftime("%H:%M"),
            "User": user_name,
            "Task ID": task_id,
            "Task Name": task_map[task_id]["task_name"],
            "List": task_map[task_id]["list_name"],
            "Duration (h)": ms_to_hours(dur_ms),
            "Duration (ms)": dur_ms,
        })

    df = pd.DataFrame(rows)
    if df.empty:
        return df
    return df.sort_values(["Date", "User", "Task Name"]).reset_index(drop=True)


def build_summary_df(detail_df: pd.DataFrame) -> pd.DataFrame:
    if detail_df.empty:
        return pd.DataFrame(columns=["Date", "User", "Total Hours"])
    g = (
        detail_df.groupby(["Date", "User"], as_index=False)["Duration (h)"]
        .sum()
        .rename(columns={"Duration (h)": "Total Hours"})
    )
    return g.sort_values(["Date", "User"]).reset_index(drop=True)


# ---------- Google Sheets ----------
def get_gspread_client() -> gspread.Client:
    # Ưu tiên JSON ENV; nếu không có thì dùng file path
    sa_json = _getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    sa_file = _getenv("GOOGLE_SERVICE_ACCOUNT_JSON_FILE")

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]

    if sa_json:
        info = json.loads(sa_json)
        creds = Credentials.from_service_account_info(info, scopes=scopes)
    elif sa_file:
        creds = Credentials.from_service_account_file(sa_file, scopes=scopes)
    else:
        logging.error("Thiếu GOOGLE_SERVICE_ACCOUNT_JSON (hoặc GOOGLE_SERVICE_ACCOUNT_JSON_FILE)")
        sys.exit(1)

    return gspread.authorize(creds)


def get_or_create_worksheet(sh: gspread.Spreadsheet, title: str) -> gspread.Worksheet:
    try:
        return sh.worksheet(title)
    except gspread.WorksheetNotFound:
        return sh.add_worksheet(title=title, rows="100", cols="20")


def write_df(ws: gspread.Worksheet, df: pd.DataFrame, append: bool) -> None:
    """
    - append=False: clear tab rồi ghi lại header + data
    - append=True : nếu tab trống -> ghi header + data, ngược lại -> chỉ append data rows
    """
    if not append:
        ws.clear()
        if df.empty:
            ws.update("A1", [["No data"]])
            return
        values = [df.columns.tolist()] + df.values.tolist()
        ws.update("A1", values)
        return

    # Append mode
    if df.empty:
        return

    existing = ws.get_all_values()
    if not existing:
        # sheet trống -> ghi header + data
        values = [df.columns.tolist()] + df.values.tolist()
        ws.update("A1", values)
    else:
        # sheet có dữ liệu -> chỉ append data rows
        start_row = len(existing) + 1
        ws.update(f"A{start_row}", df.values.tolist())


# ---------- Main ----------
def main():
    # Env bắt buộc
    _require_env([
        "CLICKUP_TOKEN",
        "CLICKUP_TEAM_ID",
        "CLICKUP_FOLDER_ID",
        "SHEET_ID",
    ])

    tz_name = _getenv("TIMEZONE", "Asia/Ho_Chi_Minh")
    mode = _getenv("RANGE_MODE", "yesterday")
    tab_name = _getenv("SHEET_TAB", "TimeReport")
    append_mode = _getenv("APPEND_MODE", "false").lower() == "true"

    start_ms, end_ms, start_local, end_local = parse_time_range(tz_name, mode)
    logging.info(f"Khung thời gian ({mode}) local: {start_local} → {end_local}")

    # 1) Build task map trong Folder
    task_map = gather_folder_task_map(_getenv("CLICKUP_FOLDER_ID"))

    # 2) Lấy time entries toàn team theo thời gian
    entries = get_team_time_entries(_getenv("CLICKUP_TEAM_ID"), start_ms, end_ms)
    logging.info(f"Time entries fetch được: {len(entries)}")

    # 3) Lọc & build DataFrame chi tiết
    detail = build_detail_df(entries, task_map, tz_name)
    summary = build_summary_df(detail)

    # 4) Ghi Google Sheet
    gc = get_gspread_client()
    sh = gc.open_by_key(_getenv("SHEET_ID"))

    # tab chi tiết
    ws_detail = get_or_create_worksheet(sh, tab_name)
    write_df(ws_detail, detail, append=append_mode)

    # tab tổng hợp
    ws_summary = get_or_create_worksheet(sh, f"{tab_name}-Summary")
    write_df(ws_summary, summary, append=False)

    logging.info("Đã ghi Google Sheet thành công.")


if __name__ == "__main__":
    main()