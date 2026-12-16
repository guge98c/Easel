"""发布后数据复盘（T+N）：发布台账 → 阶段快照 → 基线对照 → 结论。

设计来源：jianzhou-media-workbench 的 app/api/retro.py（见舟工作台）。
搬过来的四条硬规矩：

1. 快照只追加不覆盖。同一个 T+N 事后更正，也留成一条新证据，不改历史。
2. 没做发布前预测就只记实绩（actual_only），不补造预测。
   发布页的"我猜这篇能有多少阅读"是可选填，不填就走这条。
3. 录到 T+7 才升 FINAL，之前都算 INTERIM 阶段复盘。
4. 分档跟自己账号的基线比，不用绝对阈值：
     阅读量 / 同账号基线中位数
     >= 2.0  明显起量
     >= 1.2  高于账号基线
     >= 0.8  接近账号基线
     <  0.8  低于账号基线
   基线样本不足 MIN_BASELINE_SAMPLES 时只报绝对值，不硬判。

存储用 sqlite（outputs/_retro.db），和 easel_benchmark.db 一样。
用 json 单文件做不了"追加 + 去重 + 版本"，每次全量重写会丢数据。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path

# 定稿门槛：录到 T+7 才算最终复盘
FINAL_TN = "T+7"
# 排期时点
SCHEDULE_TNS = (("T+1", 1), ("T+7", 7))
# 算基线至少要几个样本，不够就不给档位
MIN_BASELINE_SAMPLES = 5
# 分档边界
BUCKET_EDGES = ((2.0, "明显起量"), (1.2, "高于账号基线"),
                (0.8, "接近账号基线"), (0.0, "低于账号基线"))

_LOCK = threading.Lock()
_DB_PATH: Path | None = None


def configure(outputs_dir: Path) -> None:
    """由 app.py 在启动时调用，指定库文件位置。"""
    global _DB_PATH
    _DB_PATH = Path(outputs_dir) / "_retro.db"
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        conn = _conn()
        try:
            conn.executescript(_SCHEMA)
            conn.commit()
        finally:
            conn.close()


_SCHEMA = """
CREATE TABLE IF NOT EXISTS publications (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  platform TEXT NOT NULL DEFAULT '',
  profile TEXT NOT NULL DEFAULT '',
  published_at TEXT NOT NULL,
  prediction_reads INTEGER,
  prediction_note TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'publish',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshot_schedules (
  id TEXT PRIMARY KEY,
  publication_id TEXT NOT NULL,
  tn TEXT NOT NULL,
  due_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING',
  captured_at TEXT,
  UNIQUE(publication_id, tn)
);
CREATE TABLE IF NOT EXISTS publication_snapshots (
  id TEXT PRIMARY KEY,
  publication_id TEXT NOT NULL,
  tn TEXT NOT NULL,
  reads INTEGER NOT NULL DEFAULT 0,
  likes INTEGER NOT NULL DEFAULT 0,
  comments INTEGER NOT NULL DEFAULT 0,
  collects INTEGER NOT NULL DEFAULT 0,
  shares INTEGER NOT NULL DEFAULT 0,
  follows INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT '',
  taken_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS retro_reports (
  id TEXT PRIMARY KEY,
  publication_id TEXT NOT NULL,
  stage TEXT NOT NULL,
  version_no INTEGER NOT NULL DEFAULT 1,
  snapshot_hash TEXT NOT NULL,
  conclusion_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(publication_id, snapshot_hash)
);
CREATE INDEX IF NOT EXISTS idx_snap_pub ON publication_snapshots(publication_id);
CREATE INDEX IF NOT EXISTS idx_sched_pub ON snapshot_schedules(publication_id);
"""


def _conn() -> sqlite3.Connection:
    if _DB_PATH is None:
        raise RuntimeError("retro.configure() 未调用")
    c = sqlite3.connect(str(_DB_PATH), timeout=10)
    c.row_factory = sqlite3.Row
    return c


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _nid(prefix: str) -> str:
    # 必须用 uuid：早期版本用 id(object())，同一秒内连续调用会复用内存地址，
    # 生成相同 id，导致 T+7 排期被 INSERT OR IGNORE 静默吞掉。
    return prefix + uuid.uuid4().hex[:12]


def _compose_dt(date_s: str, time_s: str) -> str:
    """把排期里的 YYYY-MM-DD 和 HH:MM 拼成可比较的时间串。"""
    d = (date_s or "").strip()
    t = (time_s or "").strip() or "00:00"
    if not d:
        return _now()
    if len(t) == 5:
        t = t + ":00"
    return f"{d} {t}"


def _add_days(dt_s: str, days: int) -> str:
    try:
        base = datetime.strptime(dt_s, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        base = datetime.now()
    return (base + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------- #
# 发布台账
# --------------------------------------------------------------------------- #

def sync_from_schedule(schedule_file: Path) -> dict:
    """把 outputs/_schedule.json 里已发布的条目对账进来，并补排 T+1 / T+7。

    幂等：同一 id 不重复插入，已存在的计划不动。返回 {scanned, added}。
    """
    try:
        raw = json.loads(Path(schedule_file).read_text(encoding="utf-8"))
    except Exception:
        return {"scanned": 0, "added": 0}
    if not isinstance(raw, list):
        return {"scanned": 0, "added": 0}

    scanned = added = 0
    with _LOCK:
        conn = _conn()
        try:
            for it in raw:
                if not isinstance(it, dict):
                    continue
                if (it.get("kind") or "content") != "content":
                    continue
                if (it.get("status") or "") != "published":
                    continue
                pid = str(it.get("id") or "").strip()
                title = (it.get("title") or "").strip()
                if not pid or not title or title == "未命名":
                    continue
                scanned += 1
                exists = conn.execute(
                    "SELECT 1 FROM publications WHERE id=?", (pid,)).fetchone()
                if exists:
                    continue
                when = _compose_dt(it.get("date"), it.get("time"))
                conn.execute(
                    "INSERT INTO publications(id,title,platform,profile,published_at,"
                    "prediction_reads,prediction_note,source,created_at)"
                    " VALUES(?,?,?,?,?,NULL,'','publish',?)",
                    (pid, title, str(it.get("platform") or ""),
                     str(it.get("profile") or ""), when, _now()))
                _ensure_schedules(conn, pid, when)
                added += 1
            conn.commit()
        finally:
            conn.close()
    return {"scanned": scanned, "added": added}


def _ensure_schedules(conn: sqlite3.Connection, pub_id: str, published_at: str) -> None:
    for tn, days in SCHEDULE_TNS:
        due = _add_days(published_at, days)
        conn.execute(
            "INSERT OR IGNORE INTO snapshot_schedules(id,publication_id,tn,due_at,status)"
            " VALUES(?,?,?,?,'PENDING')", (_nid("SCH"), pub_id, tn, due))


def add_publication(title: str, platform: str = "", profile: str = "",
                    published_at: str = "", prediction_reads: int | None = None,
                    prediction_note: str = "") -> dict:
    """手工补一条发布记录（发布页没走自动回流时用）。"""
    title = (title or "").strip()
    if not title:
        raise ValueError("标题不能为空")
    pid = _nid("PUB")
    when = published_at or _now()
    with _LOCK:
        conn = _conn()
        try:
            conn.execute(
                "INSERT INTO publications(id,title,platform,profile,published_at,"
                "prediction_reads,prediction_note,source,created_at)"
                " VALUES(?,?,?,?,?,?,?,'manual',?)",
                (pid, title, platform or "", profile or "", when,
                 prediction_reads, (prediction_note or "")[:300], _now()))
            _ensure_schedules(conn, pid, when)
            conn.commit()
        finally:
            conn.close()
    return {"id": pid, "title": title, "published_at": when}


def set_prediction(pub_id: str, reads: int | None, note: str = "") -> dict:
    """补填/修改发布前判断。reads=None 表示撤掉预测，回到只记实绩。"""
    with _LOCK:
        conn = _conn()
        try:
            row = conn.execute("SELECT id FROM publications WHERE id=?", (pub_id,)).fetchone()
            if not row:
                raise ValueError("发布记录不存在")
            conn.execute("UPDATE publications SET prediction_reads=?, prediction_note=? WHERE id=?",
                         (reads, (note or "")[:300], pub_id))
            conn.commit()
        finally:
            conn.close()
    return {"ok": True}


# --------------------------------------------------------------------------- #
# 快照
# --------------------------------------------------------------------------- #

_METRIC_KEYS = ("reads", "likes", "comments", "collects", "shares", "follows")


def capture_snapshot(pub_id: str, tn: str, metrics: dict, note: str = "") -> dict:
    """录入某 T+N 的真实数据。只追加，同一 T+N 再录就是一条新的校正证据。"""
    tn = (tn or "").strip()
    vals = {k: int(metrics.get(k) or 0) for k in _METRIC_KEYS}
    with _LOCK:
        conn = _conn()
        try:
            pub = conn.execute("SELECT id FROM publications WHERE id=?", (pub_id,)).fetchone()
            if not pub:
                raise ValueError("发布记录不存在")
            sched = conn.execute(
                "SELECT id FROM snapshot_schedules WHERE publication_id=? AND tn=?",
                (pub_id, tn)).fetchone()
            if not sched:
                raise ValueError(f"该发布记录没有 {tn} 计划，先确认标题和发布记录")
            sid = _nid("SNAP")
            conn.execute(
                "INSERT INTO publication_snapshots(id,publication_id,tn,reads,likes,"
                "comments,collects,shares,follows,note,taken_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (sid, pub_id, tn, vals["reads"], vals["likes"], vals["comments"],
                 vals["collects"], vals["shares"], vals["follows"],
                 (note or "")[:300], _now()))
            conn.execute(
                "UPDATE snapshot_schedules SET status='CAPTURED', captured_at=? WHERE id=?",
                (_now(), sched["id"]))
            conn.commit()
        finally:
            conn.close()
    return {"id": sid, "tn": tn, "note": "快照已追加；同一 T+N 再提交会作为校正证据保留"}


def _list_snapshots(conn: sqlite3.Connection, pub_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM publication_snapshots WHERE publication_id=? ORDER BY taken_at, rowid",
        (pub_id,)).fetchall()
    return [dict(r) for r in rows]


def _snapshot_hash(snaps: list[dict]) -> str:
    key = [{k: s.get(k) for k in ("id", "tn", *_METRIC_KEYS, "taken_at")} for s in snaps]
    return hashlib.sha256(
        json.dumps(key, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# 基线
# --------------------------------------------------------------------------- #

def _baseline(conn: sqlite3.Connection, platform: str, profile: str,
              exclude_id: str) -> dict:
    """同平台（有画像就同画像）已录 T+7 的阅读量中位数。样本不足返回实际样本数。"""
    sql = ("SELECT s.reads FROM publication_snapshots s"
           " JOIN publications p ON p.id=s.publication_id"
           " WHERE s.tn=? AND p.platform=? AND s.publication_id<>?")
    args: list = [FINAL_TN, platform or "", exclude_id]
    if profile:
        sql += " AND p.profile=?"
        args.append(profile)
    rows = [r["reads"] for r in conn.execute(sql, args).fetchall()]
    rows.sort()
    n = len(rows)
    if n == 0:
        return {"sample": 0, "median": None}
    mid = n // 2
    median = rows[mid] if n % 2 else (rows[mid - 1] + rows[mid]) / 2
    return {"sample": n, "median": median}


def _bucket(reads: int, base: dict) -> tuple[str, float | None, str]:
    """返回 (档位, 比值, 说明)。样本不足不硬判。"""
    if base["sample"] < MIN_BASELINE_SAMPLES or not base.get("median"):
        return ("基线样本不足", None,
                f"同账号已定稿样本 {base['sample']} 条，满 {MIN_BASELINE_SAMPLES} 条才出档位")
    ratio = reads / base["median"] if base["median"] else 0.0
    for edge, label in BUCKET_EDGES:
        if ratio >= edge:
            return (label, round(ratio, 2), f"账号基线中位 {int(base['median'])}，本篇是它的 {round(ratio, 2)} 倍")
    return ("低于账号基线", 0.0, "")


# --------------------------------------------------------------------------- #
# 复盘报告
# --------------------------------------------------------------------------- #

def generate_report(pub_id: str) -> dict:
    """有快照才能生成。有 T+7 升 FINAL，否则 INTERIM。同一快照集合不重复生成。"""
    with _LOCK:
        conn = _conn()
        try:
            pub_row = conn.execute("SELECT * FROM publications WHERE id=?", (pub_id,)).fetchone()
            if not pub_row:
                raise ValueError("发布记录不存在")
            pub = dict(pub_row)
            snaps = _list_snapshots(conn, pub_id)
            if not snaps:
                raise ValueError("至少录入一个真实快照后才能复盘")

            h = _snapshot_hash(snaps)
            old = conn.execute(
                "SELECT * FROM retro_reports WHERE publication_id=? AND snapshot_hash=?",
                (pub_id, h)).fetchone()
            if old:
                return {"id": old["id"],
                        "report": json.loads(old["conclusion_json"]),
                        "stage": old["stage"], "version_no": old["version_no"],
                        "deduplicated": True,
                        "note": "当前快照集合已经复盘过，没有重复生成"}

            tns = {s["tn"] for s in snaps}
            stage = "FINAL" if FINAL_TN in tns else "INTERIM"
            latest = snaps[-1]
            reads = int(latest["reads"] or 0)
            interactions = (int(latest["likes"] or 0) + int(latest["comments"] or 0)
                            + int(latest["collects"] or 0) + int(latest["shares"] or 0))
            engagement = round(interactions / reads * 100, 2) if reads else 0.0

            base = _baseline(conn, pub["platform"], pub["profile"], pub_id)
            label, ratio, why = _bucket(reads, base)

            pred = pub.get("prediction_reads")
            if pred is not None and int(pred) > 0:
                dev = round(reads / int(pred), 2)
                pred_block = {
                    "reads": int(pred),
                    "note": pub.get("prediction_note") or "",
                    "deviation": dev,
                    "verdict": ("明显低估" if dev >= 2 else "略低估" if dev >= 1.2
                                else "猜得准" if dev >= 0.8 else "高估了"),
                    "text": f"发布前猜 {int(pred)}，实际 {reads}，是预测的 {dev} 倍",
                }
                mode = "prediction_calibration"
            else:
                pred_block = None
                mode = "actual_only"

            version_no = int((conn.execute(
                "SELECT COALESCE(MAX(version_no),0) n FROM retro_reports WHERE publication_id=?",
                (pub_id,)).fetchone()["n"]) or 0) + 1

            conclusion = {
                "mode": mode,
                "stage": stage,
                "title": pub["title"],
                "platform": pub["platform"],
                "published_at": pub["published_at"],
                "latest_tn": latest["tn"],
                "actual": {
                    "reads": reads,
                    "likes": int(latest["likes"] or 0),
                    "comments": int(latest["comments"] or 0),
                    "collects": int(latest["collects"] or 0),
                    "shares": int(latest["shares"] or 0),
                    "follows": int(latest["follows"] or 0),
                    "engagement_rate": engagement,
                    "bucket": label,
                    "bucket_ratio": ratio,
                    "bucket_reason": why,
                },
                "baseline": base,
                "prediction": pred_block,
                "calibration": (
                    "有发布前判断，已对齐预测与实绩；相关性不等于因果，结论待人工判断"
                    if pred_block else
                    "仅实绩复盘：保留真实快照，不计入预测准确率"
                ),
                "evidence_snapshot_ids": [s["id"] for s in snaps],
                "generated_at": _now(),
            }
            rid = _nid("RR")
            conn.execute(
                "INSERT INTO retro_reports(id,publication_id,stage,version_no,"
                "snapshot_hash,conclusion_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (rid, pub_id, stage, version_no, h,
                 json.dumps(conclusion, ensure_ascii=False), _now()))
            conn.commit()
        finally:
            conn.close()
    return {"id": rid, "report": conclusion, "stage": stage,
            "version_no": version_no, "deduplicated": False,
            "note": ("最终复盘已生成" if stage == "FINAL"
                     else "阶段复盘已存；录到 T+7 会自动升为定稿")}


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #

def overview() -> dict:
    with _LOCK:
        conn = _conn()
        try:
            pubs = conn.execute("SELECT COUNT(*) c FROM publications").fetchone()["c"]
            snaps = conn.execute("SELECT COUNT(*) c FROM publication_snapshots").fetchone()["c"]
            done = conn.execute(
                "SELECT COUNT(DISTINCT publication_id) c FROM retro_reports").fetchone()["c"]
            pending = conn.execute(
                "SELECT COUNT(*) c FROM snapshot_schedules WHERE status='PENDING'").fetchone()["c"]
            baseline_n = conn.execute(
                "SELECT COUNT(DISTINCT publication_id) c FROM publication_snapshots WHERE tn=?",
                (FINAL_TN,)).fetchone()["c"]
        finally:
            conn.close()
    return {"publications": pubs, "snapshots": snaps,
            "retros_completed": done, "snapshots_pending": pending,
            "baseline_sample": baseline_n,
            "baseline_ready": baseline_n >= MIN_BASELINE_SAMPLES}


def list_due() -> list[dict]:
    """全部发布记录 + 各自排期 + 最新报告摘要。"""
    with _LOCK:
        conn = _conn()
        try:
            pubs = [dict(r) for r in conn.execute(
                "SELECT * FROM publications ORDER BY published_at DESC").fetchall()]
            for p in pubs:
                p["schedules"] = [dict(r) for r in conn.execute(
                    "SELECT * FROM snapshot_schedules WHERE publication_id=? ORDER BY due_at",
                    (p["id"],)).fetchall()]
                p["snapshots"] = _list_snapshots(conn, p["id"])
                rep = conn.execute(
                    "SELECT id,stage,version_no,created_at,conclusion_json FROM retro_reports"
                    " WHERE publication_id=? ORDER BY version_no DESC, created_at DESC LIMIT 1",
                    (p["id"],)).fetchone()
                p["latest_report"] = ({"id": rep["id"], "stage": rep["stage"],
                                       "version_no": rep["version_no"],
                                       "created_at": rep["created_at"],
                                       "conclusion": json.loads(rep["conclusion_json"])}
                                      if rep else None)
        finally:
            conn.close()
    return pubs


def get_publication(pub_id: str) -> dict | None:
    for p in list_due():
        if p["id"] == pub_id:
            return p
    return None