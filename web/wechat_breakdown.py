# -*- coding: utf-8 -*-
"""公众号拆解工位。

职责：拼提示词（情报卡 + 正文 + 六点要求）→ 调模型（由调用方传 runner）→
落报告 → 抽选题 → 记台账 → 出素材卡候选。

设计约束：
- 报告路径由本模块定死，不信模型自称的「已存档在 xxx」；
- 只产 openers / templates 两类素材卡候选，不产 ammo（拆别人文章的不能当自家素材）；
- 原句、金句不进任何卡，只留方法层（结构/钩子类型/火因）；
- 台账只记六个字段，不做状态机、不回写表。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

MAX_BODY_CHARS = 8000          # 正文注入上限，超了截断并标注
MAX_PICKS = 3                  # 单篇最多抽 3 个选题
PICK_TITLE_MAX = 60
PICK_POINT_MAX = 120
RECORDS_FILE = "_wechat_records.json"

PICK_BLOCK = re.compile(r"={3,}\s*选题清单\s*START\s*={3,}(.*?)={3,}\s*选题清单\s*END\s*={3,}", re.S)
CARD_BLOCK = re.compile(r"={3,}\s*素材卡\s*START\s*={3,}(.*?)={3,}\s*素材卡\s*END\s*={3,}", re.S)
_POINT_ONE = re.compile(r"(?:^|\n)\s*\*{0,2}\s*1\s*[.、)．]\s*\**")


def strip_preamble(text: str) -> str:
    """削掉模型开头的客套与自述（「收到」「以下是拆解」等），从第 1 点开始。

    实测模型常在正文前加一句「收到，直接输出拆解结果（此前输出被截断…）」，
    这句会原样进报告和前端，必须削掉；但开头就是「1.」时不动。
    """
    text = (text or "").strip()
    if not text:
        return ""
    match = _POINT_ONE.search(text)
    if match and match.start() > 0 and len(text[:match.start()]) < 200:
        return text[match.start():].strip()
    return text


# ── 情报卡与提示词 ─────────────────────────────────────────────────

def build_card(item: dict) -> str:
    """一行情报卡：让拆解知道「它凭什么火」是数据结论，不是模型猜的。"""
    parts = []
    if item.get("account"):
        parts.append(f"账号:{item['account']}")
    if item.get("publish_time"):
        parts.append(f"发布:{item['publish_time']}")
    if item.get("reads"):
        parts.append(f"阅读:{item['reads']}")
    if item.get("likes"):
        parts.append(f"点赞:{item['likes']}")
    if item.get("interact"):
        parts.append(f"互动率:{item['interact']}")
    if item.get("fav"):
        parts.append(f"收藏率:{item['fav']}")
    if item.get("mult"):
        avg = f"（账号篇均{item['avg']}）" if item.get("avg") else ""
        parts.append(f"倍数:{item['mult']}{avg}")
    if item.get("viral"):
        parts.append(f"爆因:{item['viral']}")
    if item.get("track"):
        parts.append(f"赛道:{item['track']}")
    return "【爆款情报卡】" + "｜".join(parts)


def build_prompt(item: dict) -> str:
    """公众号档拆解提示词。只留一份，不再按平台分七套。"""
    body = (item.get("body") or "").strip()
    truncated = ""
    if len(body) > MAX_BODY_CHARS:
        body = body[:MAX_BODY_CHARS]
        truncated = "\n（正文过长，已截断到 %d 字）" % MAX_BODY_CHARS
    if not body:
        body = "（该条没有正文，只能凭情报卡判断，请在结论里明确说明依据不足）"

    return f"""你是爆款内容拆解专家（目标平台：公众号）。重点拆标题技巧、开头钩子、金句/观点密度、长文结构、引发转发的情绪点。

{build_card(item)}

待拆解内容：
标题：{item.get('title') or '（无标题）'}
正文：
{body}{truncated}

请按下面六点输出，中文分点，不要代码块：
1. **一句话概括**：这篇到底在干什么，别复述标题。
2. **钩子拆解**：开头为什么抓人，标题各层拦住了哪类人。
3. **结构套路**：分段、节奏、信息编排，点出每段只干的一件事。
4. **为什么会火**：结合上面情报卡的阅读、倍数、爆因说归因，不要泛泛说「内容好」。
5. **可复制模板**：把套路抽象成能直接套用的骨架（标题公式 + 正文几段式 + 写作纪律）。
6. **借这个套路可做的 3 个选题**：换赛道或换工具即可复制的那种。

最后另起一行输出选题清单，格式严格如下（不要代码块、不要多余文字）：
=====选题清单START=====
1. 选题一标题｜一句话要点
2. 选题二标题｜一句话要点
3. 选题三标题｜一句话要点
=====选题清单END=====

再输出两行素材卡，给素材库人工收货用：只给方法层，一行一条，用｜分隔，不要展开分析、不要摘原文句子。
=====素材卡START=====
开头句式｜一条可直接改写套用的开头写法（写成“你以为X，其实Y”这种带变量的句式，不要点评这条为什么好）
结构骨架｜一条可复用骨架，用① ② ③ 写清每段干什么
=====素材卡END====="""


# ── 结果解析 ───────────────────────────────────────────────────────

def looks_failed(result: str) -> str:
    """模型没正常出稿时返回失败原因，正常返回空串。"""
    text = (result or "").strip()
    if not text:
        return "模型没有返回内容"
    for bad in ("（无输出）", "❌ agent 执行失败", "⏱️ 请求超时",
                "output token limit", "生成**被中断**", "这条**可能没写完**"):
        if bad in text:
            return f"模型输出异常：{text[:160]}"
    if len(text) < 200:
        return f"输出过短（{len(text)} 字），不像完整拆解：{text[:160]}"
    return ""


def split_sections(result: str) -> dict[int, str]:
    """把「1. **一句话概括** …」这类六点输出切成 {序号: 正文}。

    兼容两种写法：`1. **标题**` 与 `**1. 标题**`，也兼容 `1、` 和 `1)`。
    """
    text = result or ""
    marks = list(re.finditer(r"(?:^|\n)\s*\*{0,2}\s*(\d)\s*[.、)．]\s*\**\s*[^\n*]{0,24}", text))
    sections: dict[int, str] = {}
    for index, mark in enumerate(marks):
        num = int(mark.group(1))
        start = mark.end()
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        chunk = text[start:end].strip()
        chunk = re.sub(r"^[\s:：*]+", "", chunk)
        if num not in sections and chunk:
            sections[num] = chunk
    return sections


def parse_picks(result: str) -> list[dict]:
    """从 START/END 区间里抽选题。区间缺失或格式跑偏就返回空，不硬凑。"""
    match = PICK_BLOCK.search(result or "")
    if not match:
        return []
    picks: list[dict] = []
    for line in match.group(1).splitlines():
        line = line.strip()
        if not line:
            continue
        line = re.sub(r"^\d+[.、)]\s*", "", line).strip("-*· ").strip()
        if not line:
            continue
        title, _, point = line.partition("｜")
        title = title.strip().strip("“”\"'")
        point = point.strip().strip("“”\"'")
        if not title:
            continue
        picks.append({"title": title[:PICK_TITLE_MAX], "point": point[:PICK_POINT_MAX]})
        if len(picks) >= MAX_PICKS:
            break
    return picks


def parse_skeleton(result: str) -> str:
    """抽第 5 点「可复制模板」，给写稿当燃料（≤300 字）。

    实测全文注入会撑爆输出预算，所以这里只留骨架。
    """
    section = split_sections(result).get(5, "")
    if not section:
        return ""
    text = re.sub(r"\n{2,}", "\n", section).strip()
    return text[:300]


def parse_cards(result: str, item: dict) -> dict:
    """素材卡候选：只出 openers / templates 两类，不碰 ammo。

    优先读模型给的「素材卡」区块（已经是可直接套用的句式/骨架）；
    模型没给区块时回退到第 2 点（钩子）与第 5 点（模板），只是退而求其次。
    """
    sections = split_sections(result)
    skeleton = parse_skeleton(result)
    cards: dict[str, list[dict]] = {"openers": [], "templates": []}
    source = f"拆解：{item.get('title') or '未命名'}（{item.get('account') or '未知账号'}）"

    block = CARD_BLOCK.search(result or "")
    if block:
        for line in block.group(1).splitlines():
            line = line.strip().lstrip("-*· ").strip()
            if not line:
                continue
            kind, _, content = line.partition("｜")
            content = content.strip()
            if not content or not _:
                continue
            card = {"content": content[:400], "来源": source, "验证": "D（候选，未验证）"}
            if kind.strip().startswith(("开头", "开场")):
                cards["openers"].append(card)
            elif kind.strip().startswith(("结构", "骨架", "模板")):
                cards["templates"].append(card)

    if not cards["openers"]:
        hook = re.sub(r"\s+", " ", sections.get(2, "")).strip()
        if hook:
            cards["openers"].append({"content": hook[:400], "来源": source, "验证": "D（候选，未验证）"})
    if not cards["templates"] and skeleton:
        cards["templates"].append({"content": skeleton, "来源": source, "验证": "D（候选，未验证）"})
    return cards


# ── 落盘 ───────────────────────────────────────────────────────────

def safe_name(text: str, limit: int = 12) -> str:
    """文件名清洗：去掉路径、半角与全角非法字符（全角问号/冒号同步到 Windows 会出问题）。"""
    cleaned = re.sub(r'[\\/:*?"<>|？：；“”‘’／＼｜]+', "", (text or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip(".")
    return (cleaned or "未命名")[:limit]


def report_dir(outputs_dir: str | Path, when: datetime | None = None) -> Path:
    when = when or datetime.now()
    return Path(outputs_dir) / "拆解" / when.strftime("%Y-%m-%d")


def write_report(outputs_dir: str | Path, item: dict, result: str,
                 cards: dict | None = None, when: datetime | None = None) -> dict:
    """写报告到 outputs/拆解/日期/账号_标题.md。返回相对路径等信息。"""
    when = when or datetime.now()
    folder = report_dir(outputs_dir, when)
    folder.mkdir(parents=True, exist_ok=True)
    account = safe_name(item.get("account") or "未知账号", 16)
    title = safe_name(item.get("title") or "未命名", 20)
    path = folder / f"{account}_{title}.md"

    head = [f"# 拆解报告：{item.get('title') or '未命名'}", ""]
    head.append(f"- 账号：{item.get('account') or '未知'}")
    if item.get("publish_time"):
        head.append(f"- 发布时间：{item['publish_time']}")
    if item.get("reads"):
        head.append(f"- 阅读量：{item['reads']}")
    if item.get("likes"):
        head.append(f"- 点赞量：{item['likes']}")
    if item.get("interact"):
        head.append(f"- 互动率：{item['interact']}")
    if item.get("fav"):
        head.append(f"- 收藏率：{item['fav']}")
    if item.get("mult"):
        avg = f"（账号篇均{item['avg']}）" if item.get("avg") else ""
        head.append(f"- 倍数：{item['mult']}{avg}")
    if item.get("viral"):
        head.append(f"- 爆因：{item['viral']}")
    if item.get("row"):
        head.append(f"- 来源行：第 {item['row']} 行（{item.get('status') or '待拆'}）")
    else:
        head.append("- 数据来源：手动贴入正文，无阅读/倍数数据（火因判断只能靠文本，别当数据结论）")
    head += [
        f"- 拆解时间：{when.strftime('%Y-%m-%d %H:%M')}",
        "",
        "---",
        "",
        "## 拆解结果",
        "",
        result.strip(),
    ]
    if cards and (cards.get("openers") or cards.get("templates")):
        head += ["", "---", "", "## 素材卡候选（人工搬到 Vault，不要直接入库）", ""]
        for kind, label in (("openers", "开头钩子"), ("templates", "可复制模板")):
            for card in cards.get(kind) or []:
                head += [f"### {label}", "", card["content"], "",
                         f"- {card['来源']}", f"- 验证: {card['验证']}", ""]
    path.write_text("\n".join(head), encoding="utf-8")

    rel = path.relative_to(Path(outputs_dir)).as_posix()
    return {"path": str(path), "rel": rel, "dir": folder.as_posix()}


# ── 台账（只做判重与索引，不做状态机） ─────────────────────────────

def records_path(outputs_dir: str | Path) -> Path:
    return Path(outputs_dir) / RECORDS_FILE


def load_records(outputs_dir: str | Path) -> list[dict]:
    path = records_path(outputs_dir)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("records") or []
    except Exception:  # noqa: BLE001
        return []


def is_done(outputs_dir: str | Path, key: str) -> bool:
    if not key:
        return False
    return any((r.get("key") or "") == key for r in load_records(outputs_dir))


def record_done(outputs_dir: str | Path, item: dict, report_rel: str,
                picks: int = 0, when: datetime | None = None) -> dict:
    """记一条：行号/会话/标题/时间/报告路径，六个字段封顶。"""
    when = when or datetime.now()
    path = records_path(outputs_dir)
    records = load_records(outputs_dir)
    entry = {
        "key": item.get("key") or "",
        "row": item.get("row"),
        "title": item.get("title") or "",
        "report": report_rel,
        "picks": picks,
        "at": when.strftime("%Y-%m-%d %H:%M"),
    }
    records = [r for r in records if (r.get("key") or "") != entry["key"]]
    records.append(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"updated": when.strftime("%Y-%m-%d %H:%M"), "records": records[-500:]}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return entry
