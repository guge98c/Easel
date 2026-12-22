# -*- coding: utf-8 -*-
"""公众号待拆表取料。

只读消费 `zhichangming.csv`（由 collect/fenji.py 产出，14 列），
负责三件事：读表、按产线规矩筛可拆、按行号或阅读最高取一篇。

设计约束（按产线真实规矩，不自己发明）：
- 发文满 7 天才拆（发布当天算第 0 天）；
- 同一标题只拆阅读最高的那篇；
- 拆解状态为「已拆 / 不拆 / 拆解中」的一律跳过；
- 表不存在属于正常情形（采集还没跑），返回明确提示，不抛异常、不空转。

本模块只读不写：容器对表永远只读，状态真源是表里的「拆解状态」列（人工维护）。
"""
from __future__ import annotations

import csv
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# 表名：换赛道只改环境变量或这里一行
PICK_TABLE = os.environ.get("WECHAT_PICK_TABLE", "zhichangmijing.csv")

# 与 fenji.py 输出严格对齐（顺序即列序）
COLUMNS = ("标题", "账号", "发布时间", "阅读量", "点赞量", "文章链接",
           "互动率", "收藏率", "爆因", "倍数", "账号篇均", "子赛道", "拆解状态", "正文")

MIN_AGE_DAYS = 7                 # 发文满 7 天才拆
SKIP_STATUSES = {"已拆", "不拆", "拆解中", "拆解失败"}
DONE_STATUSES = {"已拆", "不拆"}


def table_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / PICK_TABLE


# ── 小工具 ─────────────────────────────────────────────────────────

def _int(value, default: int = 0) -> int:
    try:
        return int(re.sub(r"[^\d]", "", str(value or "")) or default)
    except Exception:
        return default


def parse_time(value: str) -> datetime | None:
    """解析「2026-09-11 12:22」这类时间；解析不了返回 None。"""
    text = (value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d %H:%M", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def link_key(url: str) -> str:
    """文章稳定主键：优先 sn（重采会换会话参数，sn 不变），否则整串链接。"""
    text = (url or "").strip()
    if not text:
        return ""
    try:
        sn = (parse_qs(urlparse(text).query).get("sn") or [""])[0].strip()
        if sn:
            return f"sn:{sn}"
    except Exception:
        pass
    return text


def title_key(title: str) -> str:
    """同题判定用的归一化标题：去空白与标点。"""
    return re.sub(r"[\s\W_]+", "", (title or "")).lower()


def row_to_item(row: dict, row_no: int) -> dict:
    """CSV 行 → 干净材料。字段名保持中文原列名可追溯，另给常用别名。"""
    return {
        "row": row_no,
        "key": link_key(row.get("文章链接", "")),
        "title": (row.get("标题") or "").strip(),
        "account": (row.get("账号") or "").strip(),
        "publish_time": (row.get("发布时间") or "").strip(),
        "reads": _int(row.get("阅读量")),
        "likes": _int(row.get("点赞量")),
        "link": (row.get("文章链接") or "").strip(),
        "interact": (row.get("互动率") or "").strip(),
        "fav": (row.get("收藏率") or "").strip(),
        "viral": (row.get("爆因") or "").strip(),
        "mult": (row.get("倍数") or "").strip(),
        "avg": (row.get("账号篇均") or "").strip(),
        "track": (row.get("子赛道") or "").strip(),
        "status": (row.get("拆解状态") or "").strip(),
        "body": (row.get("正文") or "").strip(),
    }


# ── 读表 ───────────────────────────────────────────────────────────

def read_rows(data_dir: str | Path) -> tuple[list[dict], str]:
    """读待拆表。返回 (行列表, 错误说明)。表不存在不算错误，只是还没采。"""
    path = table_path(data_dir)
    if not path.is_file():
        return [], f"未找到待拆表 {path.name}（目录 {path.parent}）。先跑采集与分拣再拆。"
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            rows = [r for r in reader if (r.get("标题") or "").strip()]
    except Exception as exc:  # noqa: BLE001
        return [], f"待拆表解析失败：{exc}"
    for index, row in enumerate(rows):
        row["_row"] = index + 2      # 表头占第 1 行
    return rows, ""


def missing_columns(data_dir: str | Path) -> list[str]:
    """表头缺哪些预期列（缺了不致命，但要让前端知道）。"""
    path = table_path(data_dir)
    if not path.is_file():
        return list(COLUMNS)
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            header = next(csv.reader(handle), [])
    except Exception:  # noqa: BLE001
        return list(COLUMNS)
    have = set(header)
    return [c for c in COLUMNS if c not in have]


# ── 三条产线规矩 ───────────────────────────────────────────────────

def screen(rows: list[dict], now: datetime | None = None) -> dict:
    """按产线规矩筛一遍，返回可分组的结论。不修改入参。"""
    now = now or datetime.now()
    skip: list[dict] = []
    candidates: list[dict] = []

    for row in rows:
        item = row_to_item(row, row["_row"])
        if not item["title"]:
            skip.append({"row": item["row"], "title": "", "why": "无标题", "item": item})
            continue
        if item["status"] in SKIP_STATUSES:
            skip.append({"row": item["row"], "title": item["title"],
                         "why": f"状态为「{item['status']}」", "item": item})
            continue
        published = parse_time(item["publish_time"])
        if published is None:
            skip.append({"row": item["row"], "title": item["title"],
                         "why": "发布时间缺失或无法解析，无法确认满 7 天", "item": item})
            continue
        age = now - published
        if age < timedelta(days=MIN_AGE_DAYS):
            skip.append({"row": item["row"], "title": item["title"],
                         "why": f"发文 {age.days} 天，未满 {MIN_AGE_DAYS} 天", "item": item})
            continue
        candidates.append(item)

    # 同题只留阅读最高
    best: dict[str, dict] = {}
    for item in candidates:
        tk = title_key(item["title"])
        current = best.get(tk)
        if current is None or item["reads"] > current["reads"]:
            if current is not None:
                skip.append({"row": current["row"], "title": current["title"],
                             "why": f"同题已有阅读更高的一篇（行 {item['row']}，{item['reads']}）",
                             "item": current})
            best[tk] = item
        else:
            skip.append({"row": item["row"], "title": item["title"],
                         "why": f"同题已有阅读更高的一篇（行 {current['row']}，{current['reads']}）",
                         "item": item})

    eligible = sorted(best.values(), key=lambda x: -x["reads"])
    skip.sort(key=lambda x: x["row"])
    return {
        "eligible": eligible,
        "skipped": skip,
        "total": len(rows),
        "eligible_count": len(eligible),
    }


# ── 取料 ───────────────────────────────────────────────────────────

def pick(data_dir: str | Path, row_no: int | None = None, now: datetime | None = None) -> dict:
    """取一篇待拆内容。

    row_no 指定时按行号强取（但仍带上规则命中情况，供前端提示）；
    不指定时取「按规矩可拆、阅读最高」的第一篇。
    """
    rows, error = read_rows(data_dir)
    if error:
        return {"ok": False, "error": error, "item": None}
    if not rows:
        return {"ok": False, "error": "待拆表是空的，没有可拆内容。", "item": None}

    result = screen(rows, now)

    if row_no is not None:
        target = next((r for r in rows if r["_row"] == int(row_no)), None)
        if target is None:
            return {"ok": False, "error": f"待拆表里没有第 {row_no} 行。", "item": None}
        item = row_to_item(target, target["_row"])
        blocked = next((s for s in result["skipped"] if s["row"] == item["row"]), None)
        return {"ok": True, "item": item,
                "forced": True,
                "warning": blocked["why"] if blocked else ""}

    if not result["eligible"]:
        reasons = "；".join(f"行{s['row']} {s['why']}" for s in result["skipped"][:5])
        return {"ok": False, "item": None,
                "error": f"按规矩没有可拆的（共 {result['total']} 行）。前几条原因：{reasons or '未知'}",
                "skipped": result["skipped"][:20]}

    return {"ok": True, "item": result["eligible"][0], "forced": False, "warning": ""}


def listing(data_dir: str | Path, now: datetime | None = None) -> dict:
    """列表视图：可拆 / 被跳过，两个分组都给前端。"""
    rows, error = read_rows(data_dir)
    if error:
        return {"ok": False, "error": error, "table": PICK_TABLE,
                "eligible": [], "skipped": [], "total": 0, "missing_columns": list(COLUMNS)}
    result = screen(rows, now)
    brief = lambda it: {k: it[k] for k in
                        ("row", "title", "account", "publish_time", "reads", "likes",
                         "interact", "fav", "viral", "mult", "avg", "track", "status")}
    return {
        "ok": True, "error": "", "table": PICK_TABLE,
        "total": result["total"],
        "eligible": [brief(i) for i in result["eligible"]],
        "skipped": [{"row": s["row"], "title": s["title"], "why": s["why"]}
                    for s in result["skipped"]],
        "missing_columns": missing_columns(data_dir),
    }
