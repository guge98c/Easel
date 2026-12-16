"""发布后数据复盘（T+N）：发布台账 → 阶段快照 → 基线对照 → 结论。

机制来源：jianzhou-media-workbench 的 app/api/retro.py（见舟工作台）。
搬过来的四条硬规矩：

1. 快照只追加不覆盖。同一个 T+N 事后更正，也留成一条新证据，不改历史。
2. 没做发布前预测就只记实绩（actual_only），不补造预测。
3. 录到 T+7 才升 FINAL，之前都算 INTERIM 阶段复盘。
4. 分档跟自己账号的基线比，不用绝对阈值：
     阅读量 / 同账号基线中位数
     >= 2.0  明显起量
     >= 1.2  高于账号基线
     >= 0.8  接近账号基线
     <  0.8  低于账号基线
   基线样本不足 MIN_BASELINE_SAMPLES 时只报绝对值，不硬判。

存储：outputs/_retro.json 单文件台账，和 _schedule.json / _ideas.json 一个路子。
纯 json，人可以直接打开看、可以 diff、可以进 git、能随 vault 同步。
报告另落 outputs/retro/<日期>-<标题>.md，是给人读的快照，改它不会回写台账。
不用数据库：数据量小，一个文件足够，也不给部署添依赖。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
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

_METRIC_KEYS = ("reads", "likes", "comments", "collects", "shares", "follows")

_LOCK = threading.Lock()
_FILE: Path | None = None
_OUT_DIR: Path | None = None


def configure(outputs_dir: Path) -> None:
    """由 app.py 在启动时调用，指定台账文件和报告目录。"""
    global _FILE, _OUT_DIR
    _OUT_DIR = Path(outputs_dir)
    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    _FILE = _OUT_DIR / "_retro.json"
    if not _FILE.exists():
        _FILE.write_text(json.dumps({"version": 1, "publications": []},
                                    ensure_ascii=False, indent=2), encoding="utf-8")


# --------------------------------------------------------------------------- #
# 读写
# --------------------------------------------------------------------------- #

def _load() -> dict:
    if _FILE is None:
        raise RuntimeError("retro.configure() 未调用")
    if not _FILE.exists():
        return {"version": 1, "publications": []}
    try:
        raw = json.loads(_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"version": 1, "publications": []}
    if not isinstance(raw, dict) or not isinstance(raw.get("publications"), list):
        # 旧格式（曾经是个空数组）直接换成新结构
        return {"version": 1, "publications": []}
    return raw


def _save(data: dict) -> None:
    """先写临时文件再替换，避免写一半断电把台账写坏。"""
    if _FILE is None:
        raise RuntimeError("retro.configure() 未调用")
    tmp = _FILE.with_name(_FILE.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, _FILE)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _nid(prefix: str) -> str:
    # 用 uuid：早期版本用 id(object())，同一秒内连续调用会复用内存地址
    return prefix + uuid.uuid4().hex[:12]


def _find(data: dict, pub_id: str) -> dict | None:
    for p in data["publications"]:
        if p.get("id") == pub_id:
            return p
    return None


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


def _make_schedules(pub_id: str, published_at: str) -> list[dict]:
    return [{"id": _nid("SCH"), "tn": tn, "due_at": _add_days(published_at, days),
             "status": "PENDING", "captured_at": None}
            for tn, days in SCHEDULE_TNS]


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
        data = _load()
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
            if _find(data, pid):
                continue
            when = _compose_dt(it.get("date"), it.get("time"))
            data["publications"].append({
                "id": pid,
                "title": title,
                "platform": str(it.get("platform") or ""),
                "profile": str(it.get("profile") or ""),
                "published_at": when,
                "prediction_reads": None,
                "prediction_note": "",
                "source": "publish",
                "created_at": _now(),
                "schedules": _make_schedules(pid, when),
                "snapshots": [],
                "reports": [],
            })
            added += 1
        if added:
            _save(data)
    return {"scanned": scanned, "added": added}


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
        data = _load()
        data["publications"].append({
            "id": pid,
            "title": title,
            "platform": platform or "",
            "profile": profile or "",
            "published_at": when,
            "prediction_reads": prediction_reads,
            "prediction_note": (prediction_note or "")[:300],
            "source": "manual",
            "created_at": _now(),
            "schedules": _make_schedules(pid, when),
            "snapshots": [],
            "reports": [],
        })
        _save(data)
    return {"id": pid, "title": title, "published_at": when}


def set_prediction(pub_id: str, reads: int | None, note: str = "") -> dict:
    """补填/修改发布前判断。reads=None 表示撤掉预测，回到只记实绩。"""
    with _LOCK:
        data = _load()
        pub = _find(data, pub_id)
        if not pub:
            raise ValueError("发布记录不存在")
        pub["prediction_reads"] = reads
        pub["prediction_note"] = (note or "")[:300]
        _save(data)
    return {"ok": True}


# --------------------------------------------------------------------------- #
# 快照
# --------------------------------------------------------------------------- #

def capture_snapshot(pub_id: str, tn: str, metrics: dict, note: str = "") -> dict:
    """录入某 T+N 的真实数据。只追加，同一 T+N 再录就是一条新的校正证据。"""
    tn = (tn or "").strip()
    vals = {k: int(metrics.get(k) or 0) for k in _METRIC_KEYS}
    with _LOCK:
        data = _load()
        pub = _find(data, pub_id)
        if not pub:
            raise ValueError("发布记录不存在")
        sched = next((s for s in pub.get("schedules", []) if s.get("tn") == tn), None)
        if not sched:
            raise ValueError(f"该发布记录没有 {tn} 计划，先确认标题和发布记录")
        sid = _nid("SNAP")
        pub.setdefault("snapshots", []).append({
            "id": sid, "tn": tn, **vals,
            "note": (note or "")[:300], "taken_at": _now()})
        sched["status"] = "CAPTURED"
        sched["captured_at"] = _now()
        _save(data)
    return {"id": sid, "tn": tn, "note": "快照已追加；同一 T+N 再提交会作为校正证据保留"}


def _snapshot_hash(snaps: list[dict]) -> str:
    key = [{k: s.get(k) for k in ("id", "tn", *_METRIC_KEYS, "taken_at")} for s in snaps]
    return hashlib.sha256(
        json.dumps(key, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _latest_final(snaps: list[dict]) -> dict | None:
    """同一发布可能补录过多次 T+7，取最后一条当定稿数。"""
    finals = [s for s in snaps if s.get("tn") == FINAL_TN]
    return finals[-1] if finals else None


# --------------------------------------------------------------------------- #
# 基线
# --------------------------------------------------------------------------- #

def _baseline(data: dict, platform: str, profile: str, exclude_id: str) -> dict:
    """同平台（有画像就同画像）已录 T+7 的阅读量中位数。样本不足返回实际样本数。"""
    rows = []
    for p in data["publications"]:
        if p.get("id") == exclude_id:
            continue
        if (p.get("platform") or "") != (platform or ""):
            continue
        if profile and (p.get("profile") or "") != profile:
            continue
        last = _latest_final(p.get("snapshots") or [])
        if last:
            rows.append(int(last.get("reads") or 0))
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
            return (label, round(ratio, 2),
                    f"账号基线中位 {int(base['median'])}，本篇是它的 {round(ratio, 2)} 倍")
    return ("低于账号基线", 0.0, "")


# --------------------------------------------------------------------------- #
# 报告（json 台账 + md 快照）
# --------------------------------------------------------------------------- #

def _write_report_md(pub: dict, conclusion: dict, snaps: list[dict]) -> str:
    """结论另存一份 Markdown，人能直接看、能同步、能在 Obsidian 里翻。"""
    if _OUT_DIR is None:
        return ""
    day = (pub.get("published_at") or "")[:10] or datetime.now().strftime("%Y-%m-%d")
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", (pub.get("title") or "未命名")).strip("_")[:40]
    folder = _OUT_DIR / "retro"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{day}-{safe or '未命名'}.md"

    a = conclusion["actual"]
    base = conclusion["baseline"]
    lines = [
        f"# {pub.get('title') or '未命名'}",
        "",
        f"- 平台：{pub.get('platform') or '未指定'}",
        f"- 发布时间：{pub.get('published_at')}",
        f"- 本次复盘：{conclusion['generated_at']}（第 {conclusion.get('version_no', 1)} 版 · "
        f"{'定稿' if conclusion['stage'] == 'FINAL' else '阶段'}）",
        f"- 最新时点：{conclusion['latest_tn']}",
        "",
        "## 真实数据",
        "",
    ]
    for s in snaps:
        lines.append(
            f"- {s['tn']}（{s['taken_at']}）：阅读 {s['reads']}，赞 {s['likes']}，"
            f"评论 {s['comments']}，收藏 {s['collects']}，转发 {s['shares']}，涨粉 {s['follows']}")
    lines += ["", "## 结论", ""]
    bucket_line = f"- 档位：{a['bucket']}"
    if a.get("bucket_ratio") is not None:
        bucket_line += f"（{a['bucket_ratio']} 倍）"
    lines.append(bucket_line)
    lines.append(f"- 依据：{a['bucket_reason'] or '基线样本不足，只报绝对值'}")
    lines.append(f"- 互动率：{a['engagement_rate']}%（（赞+评+收藏+转发）/ 阅读）")
    if conclusion.get("prediction"):
        p = conclusion["prediction"]
        lines.append(
            f"- 发布前判断：猜 {p['reads']}，实际 {a['reads']}，"
            f"是预测的 {p['deviation']} 倍（{p['verdict']}）")
    else:
        lines.append("- 发布前判断：没猜过，只记实绩")
    lines += [
        "",
        "## 基线",
        "",
        f"- 同账号已定稿 {base['sample']} 条，阅读中位数 "
        f"{base['median'] if base['median'] is not None else '无'}",
        f"- 满 {MIN_BASELINE_SAMPLES} 条才出档位，不够时只报绝对值",
        "",
        "## 说明",
        "",
        conclusion["calibration"],
        "",
        "> 台账在 outputs/_retro.json，这份 md 是给人看的。",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    return str(path)


def generate_report(pub_id: str) -> dict:
    """有快照才能生成。有 T+7 升 FINAL，否则 INTERIM。同一快照集合不重复生成。"""
    with _LOCK:
        data = _load()
        pub = _find(data, pub_id)
        if not pub:
            raise ValueError("发布记录不存在")
        snaps = pub.get("snapshots") or []
        if not snaps:
            raise ValueError("至少录入一个真实快照后才能复盘")

        h = _snapshot_hash(snaps)
        for old in pub.get("reports") or []:
            if old.get("snapshot_hash") == h:
                return {"id": old.get("id"), "report": old.get("conclusion"),
                        "stage": old.get("stage"), "version_no": old.get("version_no"),
                        "deduplicated": True,
                        "note": "当前快照集合已经复盘过，没有重复生成"}

        tns = {s.get("tn") for s in snaps}
        stage = "FINAL" if FINAL_TN in tns else "INTERIM"
        latest = snaps[-1]
        reads = int(latest.get("reads") or 0)
        interactions = sum(int(latest.get(k) or 0)
                           for k in ("likes", "comments", "collects", "shares"))
        engagement = round(interactions / reads * 100, 2) if reads else 0.0

        base = _baseline(data, pub.get("platform") or "", pub.get("profile") or "", pub_id)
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

        version_no = len(pub.get("reports") or []) + 1
        conclusion = {
            "mode": mode,
            "stage": stage,
            "title": pub.get("title"),
            "platform": pub.get("platform"),
            "published_at": pub.get("published_at"),
            "latest_tn": latest.get("tn"),
            "actual": {
                "reads": reads,
                "likes": int(latest.get("likes") or 0),
                "comments": int(latest.get("comments") or 0),
                "collects": int(latest.get("collects") or 0),
                "shares": int(latest.get("shares") or 0),
                "follows": int(latest.get("follows") or 0),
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
            "evidence_snapshot_ids": [s.get("id") for s in snaps],
            "version_no": version_no,
            "generated_at": _now(),
        }
        rid = _nid("RR")
        pub.setdefault("reports", []).append({
            "id": rid, "stage": stage, "version_no": version_no,
            "snapshot_hash": h, "conclusion": conclusion, "created_at": _now()})
        _save(data)

    # md 写失败不拖垮主流程，台账已经存好了
    try:
        md_path = _write_report_md(pub, conclusion, snaps)
    except Exception:
        md_path = ""
    return {"id": rid, "report": conclusion, "stage": stage,
            "version_no": version_no, "deduplicated": False,
            "report_md": md_path,
            "note": ("最终复盘已生成" if stage == "FINAL"
                     else "阶段复盘已存；录到 T+7 会自动升为定稿")}


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #

def overview() -> dict:
    with _LOCK:
        data = _load()
    pubs = data["publications"]
    snaps = sum(len(p.get("snapshots") or []) for p in pubs)
    done = sum(1 for p in pubs if p.get("reports"))
    pending = sum(1 for p in pubs for s in (p.get("schedules") or [])
                  if s.get("status") == "PENDING")
    baseline_n = sum(1 for p in pubs if _latest_final(p.get("snapshots") or []))
    return {"publications": len(pubs), "snapshots": snaps,
            "retros_completed": done, "snapshots_pending": pending,
            "baseline_sample": baseline_n,
            "baseline_ready": baseline_n >= MIN_BASELINE_SAMPLES}


def list_due() -> list[dict]:
    """全部发布记录 + 各自排期 + 最新报告摘要。"""
    with _LOCK:
        data = _load()
    out = []
    for p in data["publications"]:
        item = dict(p)
        item["schedules"] = list(p.get("schedules") or [])
        item["snapshots"] = list(p.get("snapshots") or [])
        reports = p.get("reports") or []
        last = max(reports, key=lambda r: (r.get("version_no") or 0)) if reports else None
        item["latest_report"] = (
            {"id": last.get("id"), "stage": last.get("stage"),
             "version_no": last.get("version_no"),
             "created_at": last.get("created_at"),
             "conclusion": last.get("conclusion")} if last else None)
        out.append(item)
    out.sort(key=lambda x: x.get("published_at") or "", reverse=True)
    return out


def get_publication(pub_id: str) -> dict | None:
    for p in list_due():
        if p.get("id") == pub_id:
            return p
    return None