"""岛卡的历史留档：每次出卡顺手记一行，走势图从这里读。

只记数字，不记原话。文件放在插件数据目录下 cache/history.jsonl。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

BJ = 8 * 3600


def _bj(t: float | None = None) -> time.struct_time:
    return time.gmtime((t if t is not None else time.time()) + BJ)


def day_of(t: float) -> str:
    g = _bj(t)
    return f"{g.tm_year:04d}-{g.tm_mon:02d}-{g.tm_mday:02d}"


def make_row(p: dict, tag: str = "") -> dict:
    now = int(time.time())
    return {
        "ts": now,
        "day": day_of(now),
        "tag": tag,
        "where": p.get("where", ""),
        "coin": int(p.get("coin") or 0),
        "rate_buy": round(float(p.get("buy_px") or 0), 6),
        "rate_sell": round(float(p.get("sell_px") or 0), 6),
        "ticket": round(float(p.get("ticket") or 0), 2),
        "frozen": int(p.get("frozen") or 0),
        "save": int(p.get("save") or 0) if p.get("save") is not None else None,
        "flow_in": int(p.get("flow_in") or 0),
        "flow_out": int(p.get("flow_out") or 0),
        "bids": [{"id": b.get("id"), "now": int(b.get("now") or 0),
                  "cap": int(b.get("cap") or 0), "lead": bool(b.get("lead"))}
                 for b in (p.get("bids") or [])],
        "lots": [{"id": l.get("id"), "now": int(l.get("now") or 0), "sqm": int(l.get("sqm") or 0)}
                 for l in (p.get("lots") or [])],
    }


def record(path: Path, p: dict, min_gap: int = 300, tag: str = "") -> dict:
    """写一行。min_gap 秒内已经有记录就不重复写（除非数字变了）。"""
    path = Path(path)
    # 岛上没接上、或者解析出来是空的，别把空数字记进去污染走势
    if not (p.get("where") or p.get("coin") or p.get("bids") or p.get("buy_px")):
        return {}
    path.parent.mkdir(parents=True, exist_ok=True)
    row = make_row(p, tag)
    last = None
    if path.exists():
        try:
            with path.open("r", encoding="utf-8") as f:
                lines = f.readlines()[-1:]
            if lines:
                last = json.loads(lines[0])
        except Exception:
            last = None
    if last and row["ts"] - int(last.get("ts") or 0) < min_gap:
        same = all(row.get(k) == last.get(k) for k in ("coin", "rate_buy", "rate_sell", "ticket",
                                                       "frozen", "flow_in", "flow_out", "bids", "lots"))
        if same:
            return last
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def load(path: Path, days: int = 30, step_min: int = 0) -> list[dict]:
    """读出来。step_min>0 就按分钟抽样，图上不至于挤成一团。"""
    path = Path(path)
    rows: list[dict] = []
    if not path.exists():
        return rows
    cut = time.time() - days * 86400
    try:
        with path.open("r", encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    r = json.loads(ln)
                except Exception:
                    continue
                if int(r.get("ts") or 0) >= cut:
                    rows.append(r)
    except Exception:
        return []
    rows.sort(key=lambda r: r["ts"])
    if step_min > 0 and rows:
        out, last_t = [], 0
        for r in rows:
            if r["ts"] - last_t >= step_min * 60:
                out.append(r)
                last_t = r["ts"]
        if rows and (not out or out[-1]["ts"] != rows[-1]["ts"]):
            out.append(rows[-1])
        rows = out
    return rows


def daily(path: Path, days: int = 7) -> list[dict]:
    """按天汇总：每天最后一条数字 + 当天进出合计。"""
    rows = load(path, days=days, step_min=0)
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["day"], []).append(r)
    out = []
    for d in sorted(by):
        rs = by[d]
        out.append({
            "day": d,
            "coin": rs[-1]["coin"],
            "frozen": rs[-1]["frozen"],
            "ticket": rs[-1]["ticket"],
            "rate_buy": rs[-1].get("rate_buy", 0),
            "rate_sell": rs[-1].get("rate_sell", 0),
            "save": rs[-1].get("save"),
            "last_in": rs[-1]["flow_in"],
            "last_out": rs[-1]["flow_out"],
            "bids": rs[-1]["bids"],
            "n": len(rs),
        })
    return out
