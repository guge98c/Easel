#!/usr/bin/env python3
"""糖果梦开放平台采集器（Easel 外部数据源，v1 输出契约）。

用法:
    python trend-tgmeng.py candy ai sideline     糖果指数：按分类取
    python trend-tgmeng.py hot 人工智能 GitHub   热榜：按关键词取

鉴权:
    环境变量 TGMENG_KEY（或 EASEL_TGMENG_KEY），形如 tgm_open_xxx
    在 https://account.tgmeng.com/developer 领取

输出:
    {"version":1,"fetched_at":"...","items":[{"title","url","id","heat":{"value"}}]}
    任何失败都输出合法的空列表，避免整页报错。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

BASE = "https://api-open.tgmeng.com/v1"
LIMIT = 50


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def api_key() -> str:
    return (os.environ.get("TGMENG_KEY") or os.environ.get("EASEL_TGMENG_KEY") or "").strip()


def post(path: str, body: dict, key: str, timeout: float = 20.0) -> dict:
    request = urllib.request.Request(
        BASE + path,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "easel-trend-tgmeng/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def heat_value(item: dict) -> float:
    raw = item.get("hotScore")
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str):
        digits = "".join(ch for ch in raw if ch.isdigit() or ch == ".")
        try:
            return float(digits)
        except ValueError:
            return 0.0
    return 0.0


def to_items(rows: object) -> list[dict]:
    out: list[dict] = []
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = row.get("title")
        if not isinstance(title, str) or not title.strip():
            continue
        title = title.strip()[:1000]
        url = row.get("url")
        url = url.strip() if isinstance(url, str) else ""
        identifier = row.get("id")
        if not isinstance(identifier, str) or not identifier:
            identifier = hashlib.sha256((url or title).encode("utf-8")).hexdigest()[:24]
        out.append({"id": identifier[:512], "title": title, "url": url,
                    "heat": {"value": heat_value(row)}})
    return out


def main() -> int:
    mode = (sys.argv[1] if len(sys.argv) > 1 else "candy").lower()
    values = [v for v in sys.argv[2:] if v]
    key = api_key()
    items: list[dict] = []
    if key and values:
        try:
            if mode == "hot":
                payload = post("/hot/search", {"mode": "REALTIME", "keywords": values, "limit": LIMIT}, key)
            else:
                payload = post("/candy/search", {"categories": values, "limit": LIMIT}, key)
            data = payload.get("data") if isinstance(payload, dict) else None
            items = to_items((data or {}).get("items") if isinstance(data, dict) else None)
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as error:
            print(f"[tgmeng] {mode} {values} 失败: {error}", file=sys.stderr)
            items = []
    json.dump({"version": 1, "fetched_at": now_iso(), "items": items},
              sys.stdout, ensure_ascii=False, allow_nan=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())