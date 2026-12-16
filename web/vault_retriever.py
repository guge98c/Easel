"""Easel 素材库读取模块 (vault-reader)

把 Obsidian vault 当成素材库，真实目录结构：
    平台 -> 账号文件夹 -> 赛道子文件夹(可选)
例如：  /data/vault/Gzh/zhichangmijing/ammo/xxx.md
        /data/vault/Gzh/zhichangmijing/避坑红线.md

2026-12-16 起改为「全量读取」，不再做向量 / BM25 检索。两条理由：
1. Easel 的执行引擎是 OpenClaw（Agent），本身带文件工具，能自己去读挂载目录。
   这里保留的只是「给前端一次拿全」的便利接口，不是让 AI 依赖它才能看到素材。
2. 素材量在上限以内时全读比检索更准——检索会漏，全读不会。
   向量层（lancedb + fastembed + bge-small-zh-v1.5）已从 Dockerfile 移除，镜像同步瘦身。

上限：单次最多读 MAX_MATERIALS 条。超出时按修改时间取最新的，
     并在上下文里明确告诉 AI「只加载了一部分」，避免它误以为素材已经读完。
"""
from __future__ import annotations
import os
from pathlib import Path
from typing import Optional

# 平台 -> vault 顶层文件夹名（一个平台一个文件夹；多账号时在该文件夹下分账号子目录）
PLATFORM_FOLDER = {
    "公众号": "Gzh",
    "微信公众号": "Gzh",
    "小红书": "Xhs",
    "抖音": "Douyin",
    "视频号": "Video",
    "知乎": "Zhihu",
    "B站": "Bili",
    "快手": "Kuaishou",
}

# 写稿时强制注入（量少可控，始终携带）
_ALWAYS_PITFALL_FILES = ("避坑红线.md",)
# 写稿时不自动注入（内容会随时间膨胀），需显式请求才加载
_C_LEVEL_FILES = ("C级避坑清单.md",)
_ALL_PITFALL_FILES = _ALWAYS_PITFALL_FILES + _C_LEVEL_FILES

# 单次最多读多少条素材。超过就按 mtime 取最近的，并在上下文里标注「只加载了一部分」。
# 想调大：参数在 collect/params.toml 之外，这里改一行即可，但要同时确认模型上下文够用。
MAX_MATERIALS = 60
# 单条素材超过这么多字符就截断，防止一条长文吃掉全部预算
MAX_CHARS_PER_MATERIAL = 4000


def _safe_name(name: str, what: str) -> str:
    """校验平台/账号/赛道名，禁止路径分隔符与 . / ..（防路径穿越读到 vault 外的文件）。"""
    n = (name or "").strip()
    if not n or n in (".", "..") or "/" in n or "\\" in n or "\x00" in n:
        raise ValueError(f"非法的{what}名：{name!r}")
    return n


def _account_dir(platform: str, account: str, root: str = "/data/vault") -> Path:
    pf = PLATFORM_FOLDER.get((platform or "").strip())
    if pf is None:
        # 未知平台绝不静默回落到 Gzh——否则可能因拼错平台而读到别的素材库
        raise ValueError(f"未知平台：{platform}（已知：{'/'.join(PLATFORM_FOLDER)}）")
    return Path(root) / pf / _safe_name(account, "账号")


def list_accounts(platform: str, root: str = "/data/vault") -> list[str]:
    """列出某平台下的全部账号文件夹（前端第二级选择器数据源）。"""
    pf = PLATFORM_FOLDER.get((platform or "").strip())
    if pf is None:
        return []
    base = Path(root) / pf
    if not base.exists():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir())


def list_tracks(platform: str, account: str, root: str = "/data/vault") -> list[str]:
    """列出某账号下的赛道子文件夹（若账号直接放素材则可为空）。"""
    base = _account_dir(platform, account, root)
    if not base.exists():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir())


def read_all(platform: str, account: str, root: str = "/data/vault",
             track: Optional[str] = None, limit: Optional[int] = None) -> tuple[list[dict], int]:
    """递归读取该账号（或赛道）下的全部素材 .md，返回 (素材列表, 总条数)。

    避坑文件（避坑红线.md / C级避坑清单.md）不在这里返回，走 retrieve_pitfall。
    超出 limit 时按文件修改时间取最新的那批。
    """
    base = _account_dir(platform, account, root)
    folder = base / _safe_name(track, "赛道") if track else base
    if not folder.exists():
        return [], 0

    files = []
    for md in folder.rglob("*.md"):
        if md.name in _ALL_PITFALL_FILES:
            continue
        try:
            st = md.stat()
        except OSError:
            continue
        files.append((st.st_mtime_ns, md))
    files.sort(key=lambda x: -x[0])  # 最新的在前
    total = len(files)

    cap = MAX_MATERIALS if limit is None else max(1, int(limit))
    picked = files[:cap]

    out = []
    for _, md in picked:
        try:
            text = md.read_text(encoding="utf-8")
        except Exception:
            continue
        if len(text) > MAX_CHARS_PER_MATERIAL:
            text = text[:MAX_CHARS_PER_MATERIAL] + "\n…（本条超长，已截断）"
        out.append({
            "source": str(md),
            "title": md.stem,
            "text": text.strip(),
        })
    return out, total


def retrieve_pitfall(platform: str, account: str, root: str = "/data/vault",
                     track: Optional[str] = None,
                     include_c_level: bool = False) -> str:
    """读取该账号(或赛道)下的避坑文件全文。
    默认只返回 避坑红线.md（写稿时强制注入，量少可控）。
    当 include_c_level=True 时才额外加载 C级避坑清单.md（按需，避免膨胀）。"""
    base = _account_dir(platform, account, root)
    candidates = [base / _safe_name(track, "赛道")] if track else [base]
    files_to_load = list(_ALWAYS_PITFALL_FILES)
    if include_c_level:
        files_to_load = files_to_load + list(_C_LEVEL_FILES)
    parts = []
    for folder in candidates:
        if not folder.exists():
            continue
        for name in files_to_load:
            p = folder / name
            if p.is_file():
                parts.append(p.read_text(encoding="utf-8"))
    if not parts:
        for folder in candidates:
            for md in folder.rglob("*.md"):
                if any(k in md.name for k in ("避坑", "红线")) and md.name not in _ALL_PITFALL_FILES:
                    parts.append(md.read_text(encoding="utf-8"))
                elif include_c_level and "C级" in md.name and md.name not in _ALL_PITFALL_FILES:
                    parts.append(md.read_text(encoding="utf-8"))
    return "\n\n---\n\n".join(parts)


def compose_context(materials: list[dict], pitfall: str, total: Optional[int] = None,
                    include_c_level: bool = False) -> str:
    """把「该账号的全部素材 + 避坑红线」拼成注入写稿的上下文。

    关键点：必须如实告诉 AI 素材是「全部」还是「只是最新的 N 条」，
    否则它会以为没看到的就是不存在，转而自己编。
    """
    total = len(materials) if total is None else total
    truncated = total > len(materials)

    if truncated:
        head = f"【素材库｜共 {total} 条，本次加载最新的 {len(materials)} 条（未加载全部）】"
    elif materials:
        head = f"【素材库｜全部 {len(materials)} 条】"
    else:
        head = "【素材库｜空】"

    lines = [head]
    if materials:
        for i, m in enumerate(materials, 1):
            lines.append(f"\n--- 素材 {i}｜{m['title']} ---")
            lines.append(m["text"])
    else:
        lines.append("\n（该账号下没有任何素材文件）")

    lines.append(
        "\n【使用规则】\n"
        "1. 每条素材开头带「来源:」和「验证:」两行，引用时原样保留出处，不得改写或省略。\n"
        "2. 素材里没有的案例、数据、人物、时间、事件，一律不得编造。\n"
        "3. 没有可用素材时，直接说明「素材库无可用素材」，不要用通用道理凑篇幅。\n"
        "4. 素材里若有「用过:」一行，那是这条素材的历史使用效果，选料时参考它。"
    )

    if pitfall:
        label = "⚠️ 避坑红线（写稿时严禁违反，不得作为正向素材引用）"
        if include_c_level:
            label += " / C级反面案例"
        lines.append(f"\n\n【{label}】")
        lines.append(pitfall)

    return "\n".join(lines)


def retrieve_bundle(platform: str, account: str, query: str = "", top_k: Optional[int] = None,
                    root: str = "/data/vault", track: Optional[str] = None,
                    include_c_level: bool = False) -> dict:
    """一次搞定：读全部素材 + 读避坑 + 拼上下文。

    签名保持与旧版一致（含 query / top_k），但 query 已不再参与筛选——
    现在按文件修改时间取最新的 top_k 条（默认 MAX_MATERIALS）。
    返回 {materials, pitfall, context, total}，供 /api/vault/retrieve 直接使用。
    """
    mats, total = read_all(platform, account, root=root, track=track, limit=top_k)
    pit = retrieve_pitfall(platform, account, root=root, track=track,
                           include_c_level=include_c_level)
    return {
        "materials": mats,
        "pitfall": pit,
        "context": compose_context(mats, pit, total=total, include_c_level=include_c_level),
        "total": total,
    }


def assemble_context(platform: str, account: str, query: str = "",
                     root: str = "/data/vault", track: Optional[str] = None,
                     top_k: Optional[int] = None) -> str:
    """保留兼容：给定账号，一条龙产出写稿上下文（不含 C级）。"""
    return retrieve_bundle(platform, account, query=query, top_k=top_k, root=root,
                           track=track, include_c_level=False)["context"]


def tree(root: str = "/data/vault") -> list[dict]:
    """素材库完整结构：平台 -> 账号 -> 文件（标注 pitfall/material）。供前端素材库页面展示。"""
    label = {v: k for k, v in PLATFORM_FOLDER.items()}
    result = []
    known = set(PLATFORM_FOLDER.values())
    root_path = Path(root)
    if not root_path.exists():
        return result
    for pf in sorted(p for p in root_path.iterdir() if p.is_dir()):
        if pf.name not in known:
            continue
        accounts = []
        for acc in sorted(a for a in pf.iterdir() if a.is_dir()):
            files = []
            for md in sorted(acc.rglob("*.md")):
                rel = str(md.relative_to(acc))
                is_pit = md.name in _ALL_PITFALL_FILES or any(k in md.name for k in ("避坑", "红线", "C级"))
                files.append({"name": md.name, "rel": rel,
                              "kind": ("pitfall" if is_pit else "material"),
                              "size": md.stat().st_size})
            accounts.append({"account": acc.name, "files": files})
        result.append({"platform": label.get(pf.name, pf.name), "folder": pf.name, "accounts": accounts})
    return result


if __name__ == "__main__":
    import sys
    plat, acc = sys.argv[1], sys.argv[2]
    rt = sys.argv[3] if len(sys.argv) > 3 else "/data/vault"
    print("== 账号列表 ==")
    print("  " + (" / ".join(list_accounts(plat, root=rt)) or "(无)"))
    mats, total = read_all(plat, acc, root=rt)
    print(f"\n平台={plat} 账号={acc} 共 {total} 条，读取 {len(mats)} 条")
    for i, m in enumerate(mats, 1):
        print(f"  {i}. {m['title']}  ({len(m['text'])} 字)  <- {m['source'].split('/')[-1]}")
    pit = retrieve_pitfall(plat, acc, root=rt)
    if pit:
        print(f"\n避坑红线预览({len(pit)}字): {pit[:120]}")