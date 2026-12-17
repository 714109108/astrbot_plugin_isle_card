"""走势：和岛卡同一套纸色、同一个字体，把数字拉成线。

两种用法：
- chart.build_section(rows, daily) → 一段 <div class="sec">，直接拼进岛卡长图里
- chart.build_html(rows, daily, ...) → 单独一张走势页（/岛卡走势）

SVG 里的字号都写成内联属性，合并进岛卡时不吃岛卡的样式。
"""
from __future__ import annotations

import time

BJ = 8 * 3600

COLORS = ["#c87f3a", "#3d77a7", "#4e9e6e", "#b5623f", "#7b5ea7",
          "#2f8f8a", "#c96a3c", "#5b7a4a", "#8a7761"]
AX = 15          # 坐标轴上的小字
LB = 17          # 末点的数字
W = 720
PAD_L, PAD_R, PAD_T, PAD_B = 84, 100, 18, 40


def _hhmm(ts: int) -> str:
    g = time.gmtime(ts + BJ)
    return f"{g.tm_mon}/{g.tm_mday} {g.tm_hour:02d}:{g.tm_min:02d}"


def _nice(v: float) -> str:
    v = float(v)
    if v == 0:
        return "0"
    a = abs(v)
    if a < 0.01:            # 汇率这种，四位小数
        return f"{v:.4f}"
    if a < 1:
        return f"{v:.2f}"
    if a >= 10000:
        return f"{v/1000:.1f}k"
    return f"{v:,.0f}"


def _ax(x, y, txt, anchor="middle", color="#8a7761", size=AX, bold=False, extra=""):
    w = ' font-weight="700"' if bold else ""
    size = round(size * 1.15, 1)
    return (f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" font-size="{size}" '
            f'fill="{color}"{w}{extra}>{txt}</text>')


def _plot(series: list[dict], height: int, unit: str = "") -> str:
    """series: [{"name":..,"color":..,"dash":bool,"fill0":bool,"pts":[(ts,val),..]}]"""
    pts_all = [p for s in series for p in s["pts"]]
    if not pts_all:
        return ""
    t0, t1 = min(p[0] for p in pts_all), max(p[0] for p in pts_all)
    if t1 == t0:
        t1 = t0 + 60
    vals = [p[1] for p in pts_all]
    lo, hi = min(vals), max(vals)
    if hi == lo:
        pad0 = abs(lo) * 0.2 or 1
        lo, hi = lo - pad0, hi + pad0
    span = (hi - lo) * 0.16
    lo = max(0, lo - span) if min(vals) >= 0 else lo - span
    hi = hi + span
    iw, ih = W - PAD_L - PAD_R, height - PAD_T - PAD_B

    def X(t):
        return PAD_L + (t - t0) / (t1 - t0) * iw

    def Y(v):
        return PAD_T + (1 - (v - lo) / (hi - lo)) * ih

    end_labels: list[list] = []
    out = [f'<svg width="100%" viewBox="0 0 {W} {height}" xmlns="http://www.w3.org/2000/svg">']
    for i in range(5):
        v = lo + (hi - lo) * i / 4
        y = Y(v)
        out.append(f'<line x1="{PAD_L}" y1="{y:.1f}" x2="{W-PAD_R}" y2="{y:.1f}" stroke="#eadcc4" stroke-width="1"/>')
        out.append(_ax(PAD_L - 10, y + 5, _nice(v) + unit, anchor="end"))
    n_tick = min(4, max(2, len(series[0]["pts"])))
    for i in range(n_tick):
        t = t0 + (t1 - t0) * i / (n_tick - 1)
        x = X(t)
        out.append(f'<line x1="{x:.1f}" y1="{PAD_T}" x2="{x:.1f}" y2="{PAD_T+ih}" stroke="#f2e8d7" stroke-width="1"/>')
        out.append(_ax(x, height - 12, _hhmm(int(t))))

    for s in series:
        pts = s["pts"]
        if not pts:
            continue
        line = " ".join(f'{"M" if i == 0 else "L"}{X(t):.1f},{Y(v):.1f}' for i, (t, v) in enumerate(pts))
        if s.get("fill0"):
            area = line + f' L{X(pts[-1][0]):.1f},{Y(0):.1f} L{X(pts[0][0]):.1f},{Y(0):.1f} Z'
            out.append(f'<path d="{area}" fill="{s["color"]}" opacity="0.14"/>')
            out.append(f'<path d="{line}" fill="none" stroke="{s["color"]}" stroke-width="2" opacity="0.55"/>')
            continue
        dash = ' stroke-dasharray="8 6"' if s.get("dash") else ""
        op = f' stroke-opacity="{s["alpha"]}"' if s.get("alpha") else ""
        out.append(f'<path d="{line}" fill="none" stroke="{s["color"]}" stroke-width="{2 if s.get("dash") else 3.2}"'
                   f' stroke-linejoin="round" stroke-linecap="round"{dash}{op}/>')
        if not s.get("dash"):
            lt, lv = pts[-1]
            out.append(f'<circle cx="{X(lt):.1f}" cy="{Y(lv):.1f}" r="5.5" fill="{s["color"]}" '
                       f'stroke="#fdf9f0" stroke-width="2"/>')
            end_labels.append([Y(lv), _nice(lv), s["color"]])
    # 末点数字：挨太近就上下推开，别糊成一团
    end_labels.sort(key=lambda r: r[0])
    for i in range(1, len(end_labels)):
        if end_labels[i][0] - end_labels[i - 1][0] < 20:
            end_labels[i][0] = end_labels[i - 1][0] + 20
    for y, txt, color in end_labels:
        out.append(_ax(W - PAD_R + 10, y + 6, txt, anchor="start", color=color, size=LB, bold=True))
    out.append("</svg>")
    return "".join(out)


def _bars(daily: list[dict]) -> str:
    if not daily:
        return ""
    deltas, prev = [], None
    for d in daily:
        deltas.append((d["day"], (d["coin"] - prev["coin"]) if prev else 0))
        prev = d
    vals = [v for _, v in deltas]
    hi = max([abs(v) for v in vals] + [1])
    h, bw, left = 100, 30, 54
    mid = 34 + h / 2            # 顶上留出写数字的地方
    out = [f'<svg width="100%" viewBox="0 0 {W} {int(mid + h / 2 + 36)}" xmlns="http://www.w3.org/2000/svg">']
    out.append(f'<line x1="{left}" y1="{mid}" x2="{W-14}" y2="{mid}" stroke="#eadcc4" stroke-width="1"/>')
    n = len(deltas)
    step = (W - left - 20) / max(n, 1)
    for i, (day, v) in enumerate(deltas):
        cx = left + step * i + step / 2
        bh = abs(v) / hi * (h / 2)
        color = "#4e9e6e" if v >= 0 else "#b5623f"
        if v >= 0:
            y = mid - bh
            ty = y - 10
        else:
            y = mid
            ty = mid + bh + 24
        out.append(f'<rect x="{cx-bw/2:.1f}" y="{y:.1f}" width="{bw}" height="{max(bh,2):.1f}" rx="5" fill="{color}" opacity="0.88"/>')
        out.append(_ax(cx, ty, _nice(v), color=color, size=AX, bold=True))
        out.append(_ax(cx, mid + h / 2 + 28, f"{int(day[5:7])}/{int(day[8:10])}", size=AX))
    out.append("</svg>")
    return "".join(out)



def _flag(color: str, label: str, shape: str = "box") -> str:
    if shape == "area":
        chip = (f'<i style="width:16px;height:12px;border-radius:3px;display:inline-block;'
                f'background:{color};opacity:.28;border:1px solid {color}"></i>')
    elif shape == "dash":
        chip = (f'<i style="width:18px;height:0;display:inline-block;border-top:2px dashed {color};'
                f'transform:translateY(-3px)"></i>')
    elif shape == "line":
        chip = f'<i style="width:18px;height:3px;border-radius:2px;display:inline-block;background:{color}"></i>'
    else:
        chip = f'<i style="width:12px;height:12px;border-radius:3px;display:inline-block;background:{color}"></i>'
    return ('<span style="display:inline-flex;align-items:center;gap:7px;margin:0 20px 6px 0;font-size:15px;'
            f'color:#6b5844">{chip}{label}</span>')


def _legend(has_frozen: bool = False, has_bars: bool = False, has_bids: bool = False,
            has_rate: bool = False, has_sell: bool = False) -> str:
    """图下方那行说明，每种颜色干什么用。"""
    items = []
    if has_rate:
        items.append(_flag(COLORS[0], "金线 买一枚鲸币的价", "line"))
        if has_sell:
            items.append(_flag(COLORS[1], "蓝线 卖回饭票的价", "line"))
    if has_frozen:
        items.append(_flag(COLORS[1], "蓝底 冻在竞拍的钱", "area"))
    if has_bars:
        items.append(_flag("#4e9e6e", "绿柱 当天净进", "box"))
        items.append(_flag("#b5623f", "红柱 当天净出", "box"))
    if has_bids:
        items.append(_flag("linear-gradient(90deg,#c87f3a 0 33%,#3d77a7 33% 66%,#4e9e6e 66% 100%)",
                           "彩线 地在抢的现价", "line"))
        items.append(_flag("#c87f3a", "同色虚线 该地的封顶价", "dash"))
    if not items:
        return ""
    return ('<div style="display:flex;flex-wrap:wrap;padding:8px 0 2px;border-top:1px dashed #eadcc4;'
            'margin-top:6px">' + "".join(items) + '</div>')


def _series_coin(rows: list[dict]) -> list[dict]:
    s = [{"color": COLORS[0], "pts": [(r["ts"], r["coin"]) for r in rows]}]
    if any(r.get("frozen") for r in rows):
        s.append({"color": COLORS[1], "fill0": True, "pts": [(r["ts"], r["frozen"]) for r in rows]})
    return s


BID_KEEP = 86400     # 竞拍结束（最后一条记录里已经没有它）之后，地价线和图例最多再留一天


def _series_bids(rows: list[dict]) -> tuple[list[dict], list[str]]:
    """在抢的地：每条出价一条线 + 图例。已经结束满一天的，自动从线和图例里消失。"""
    now = int(time.time())      # 拿现在比，不拿最后一条记录比（好几天没出卡，旧的地也得消失）
    ids, last_seen = [], {}
    for r in rows:
        t = int(r.get("ts") or 0)
        for b in r.get("bids") or []:
            if b.get("id") not in ids:
                ids.append(b.get("id"))
            last_seen[b.get("id")] = max(last_seen.get(b.get("id"), 0), t)
    ids = [i for i in ids if now - last_seen.get(i, 0) <= BID_KEEP]
    series, legend = [], []
    for i, bid in enumerate(ids[:8]):
        pts, cap = [], 0
        for r in rows:
            for b in r.get("bids") or []:
                if b["id"] == bid:
                    pts.append((r["ts"], b["now"]))
                    cap = b.get("cap") or cap
        if not pts:
            continue
        series.append({"color": COLORS[i % len(COLORS)], "pts": pts})
        if cap:
            series.append({"color": COLORS[i % len(COLORS)], "dash": True, "alpha": 0.4,
                           "pts": [(pts[0][0], cap), (pts[-1][0], cap)]})
        c = COLORS[i % len(COLORS)]
        legend.append('<span style="display:inline-flex;align-items:center;gap:7px;margin-right:18px;'
                      f'font-size:16px;"><i style="width:12px;height:12px;border-radius:3px;'
                      f'display:inline-block;background:{c}"></i>{bid}</span>')
    return series, legend


def _series_rate(rows: list[dict]) -> tuple[list[dict], bool]:
    """汇率：买一枚（饭票）和卖回（少 10%）两条线。"""
    pts_b = [(r["ts"], r["rate_buy"]) for r in rows if r.get("rate_buy")]
    pts_s = [(r["ts"], r["rate_sell"]) for r in rows if r.get("rate_sell")]
    if len(pts_b) < 2:
        return [], False
    series = [{"color": COLORS[0], "pts": pts_b}]
    if len(pts_s) >= 2:
        series.append({"color": COLORS[1], "pts": pts_s})
    return series, len(pts_s) >= 2


def build_rate(daily: list[dict], days: int = 7) -> str:
    """汇率走势（按天，最近 7 天）：股市那种折线走势图，看波动。"""
    ds = [d for d in (daily or []) if d.get("rate_buy")][-days:]
    if not ds:
        return ""
    n = len(ds)
    W2, H = 720, 250
    L, R, T, B = 88, 104, 30, 46
    vals = [d["rate_buy"] for d in ds] + [d["rate_sell"] for d in ds if d.get("rate_sell")]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.35 if hi != lo else (abs(lo) * 0.004 or 0.00005)
    lo, hi = lo - pad, hi + pad
    pw, ph = W2 - L - R, H - T - B

    def X(i: int) -> float:
        return L + (pw * i / (n - 1) if n > 1 else pw / 2)

    def Y(v: float) -> float:
        return T + (hi - v) / (hi - lo) * ph

    out = [f'<svg width="100%" viewBox="0 0 {W2} {H}" xmlns="http://www.w3.org/2000/svg">',
           '<defs><linearGradient id="rg" x1="0" y1="0" x2="0" y2="1">'
           f'<stop offset="0" stop-color="{COLORS[0]}" stop-opacity="0.28"/>'
           f'<stop offset="1" stop-color="{COLORS[0]}" stop-opacity="0.01"/></linearGradient></defs>']
    # 网格 + 纵轴刻度
    for k in range(4):
        v = lo + (hi - lo) * k / 3
        y = Y(v)
        out.append(f'<line x1="{L}" y1="{y:.1f}" x2="{W2 - R}" y2="{y:.1f}" '
                   'stroke="#eadcc4" stroke-width="1" stroke-dasharray="3 4"/>')
        out.append(_ax(L - 8, y + 5, f"{v:.4f}", anchor="end", size=14))
    buy_pts = [(X(i), Y(d["rate_buy"])) for i, d in enumerate(ds)]
    # 买线下面那层淡色
    area = f"{L:.1f},{T + ph:.1f} " + " ".join(f"{x:.1f},{y:.1f}" for x, y in buy_pts) + f" {buy_pts[-1][0]:.1f},{T + ph:.1f}"
    out.append(f'<polygon points="{area}" fill="url(#rg)"/>')
    out.append('<polyline points="' + " ".join(f"{x:.1f},{y:.1f}" for x, y in buy_pts) +
               f'" fill="none" stroke="{COLORS[0]}" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"/>')
    # 卖回（九折），蓝虚线
    if any(d.get("rate_sell") for d in ds):
        sell_pts = [(X(i), Y(d.get("rate_sell") or 0)) for i, d in enumerate(ds)]
        out.append('<polyline points="' + " ".join(f"{x:.1f},{y:.1f}" for x, y in sell_pts) +
                   f'" fill="none" stroke="{COLORS[1]}" stroke-width="2.4" stroke-dasharray="7 5" stroke-linejoin="round"/>')
    # 点 + 数字 + 日期
    for i, d in enumerate(ds):
        x, y = buy_pts[i]
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.2" fill="#fdf9f0" stroke="{COLORS[0]}" stroke-width="2.6"/>')
        out.append(_ax(x, y - 13, f'{d["rate_buy"]:.4f}', color=COLORS[0], size=14, bold=True))
        mm, dd = int(d["day"][5:7]), int(d["day"][8:10])
        out.append(_ax(x, H - 16, f"{mm}/{dd}", size=14))
    x, y = buy_pts[-1]
    out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="7" fill="{COLORS[0]}" opacity="0.18"/>')
    out.append("</svg>")

    last, first = ds[-1], ds[0]
    diff = last["rate_buy"] - first["rate_buy"]
    pct = (diff / first["rate_buy"] * 100) if first["rate_buy"] else 0
    arrow = "▲" if diff > 0 else ("▼" if diff < 0 else "→")
    sgn = "+" if diff > 0 else ""
    f_m, f_d = int(first["day"][5:7]), int(first["day"][8:10])
    return ('<div class="ratechart">'
            f'<div class="rtitle">兑换所汇率走势 · 最近 {n} 天（每天取最后一条）</div>'
            + "".join(out)
            + f'<div class="rfoot">买一枚 <b style="color:{COLORS[0]}">¥{last["rate_buy"]:.4f}</b>'
              f'　卖回 <b style="color:{COLORS[1]}">¥{(last.get("rate_sell") or 0):.4f}</b>'
              f'　比 {f_m}/{f_d} {arrow}{sgn}{diff:.4f}（{sgn}{pct:.2f}%）'
              f'　金线 买一枚　蓝虚线 卖回（九折）</div></div>')


def build_lands(rows: list[dict]) -> str:
    """在抢的地的价格走势，接在「该办的」那一节下面。"""
    bs, legend = _series_bids(rows)
    if not bs:
        return ""
    return ('<div style="margin-top:12px">' + _plot(bs, 280)
            + f'<div class="line">{"".join(legend)}</div>'
            + _legend(False, False, True) + '</div>')


def build_html(rows: list[dict], daily: list[dict], title: str, clock: str,
               head_note: str = "走势", private: bool = True) -> str:
    """单独一张走势页：汇率 + 在抢的地。"""
    if not rows:
        body = ('<div class="sec"><div class="h"><div class="ic">∅</div><div class="name">还没有记录</div></div>'
                '<div class="empty">从今天起每次出卡都会记一笔，攒两天就能看线了。</div></div>')
        return _wrap(title, clock, head_note, body)

    last = rows[-1]
    sec1 = ""
    series, has_sell = _series_rate(rows)
    if series:
        pts = series[0]["pts"]
        d = pts[-1][1] - pts[0][1]
        sec1 = ('<div class="sec"><div class="h"><div class="ic">¥</div><div class="name">兑换所汇率</div>'
                f'<div class="n">{len(pts)} 次记录</div></div>{_plot(series, 280)}'
                f'<div class="line">现在买一枚 <b>¥{(last.get("rate_buy") or 0):.4f}</b>，'
                f'卖回 <b>¥{(last.get("rate_sell") or 0):.4f}</b>，'
                f'冻着 <b>{last.get("frozen", 0) or 0:,}</b> 鲸币。</div>'
                f'{_legend(has_rate=True, has_sell=has_sell)}</div>')

    bs, legend = _series_bids(rows)
    sec2 = ""
    if bs:
        sec2 = ('<div class="sec"><div class="h"><div class="ic">▲</div><div class="name">在抢的地</div>'
                f'<div class="n">{len(legend)} 块</div></div>{_plot(bs, 280)}'
                f'<div class="line">{"".join(legend)}</div>{_legend(has_bids=True)}</div>')
    if not sec1 and not sec2:
        sec1 = ('<div class="sec"><div class="h"><div class="ic">∅</div><div class="name">还没有可看的走势</div></div>'
                '<div class="empty">多出几张卡，汇率和地价的线就出来了。</div></div>')
    return _wrap(title, clock, head_note, sec1 + sec2)


def _wrap(title: str, clock: str, head_note: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><style>
  :root{{--paper:#f2e7d5;--card:#fdf9f0;--sunken:#fff4de;--ink:#4a3a29;--ink2:#8a7761;
        --gold:#c87f3a;--line:#eadcc4;}}
  *{{box-sizing:border-box;margin:0;padding:0;}}
  html{{background:var(--paper);}}
  body{{width:760px;color:var(--ink);font-family:"Noto Sans CJK SC",sans-serif;font-size:18px;
        line-height:1.56;padding:0 20px 26px;
        background:linear-gradient(180deg,#d9e7f3 0%,#e6e9e4 13%,#efe6d8 28%,var(--paper) 46%,var(--paper) 100%);}}
  .head{{padding:22px 4px 12px;}}
  .hl{{display:flex;align-items:center;gap:12px;}}
  .t1{{font-size:34px;font-weight:700;letter-spacing:.5px;}}
  .t2{{font-size:14px;color:#6c8199;letter-spacing:3px;}}
  .clock{{margin-left:auto;text-align:right;font-size:15px;color:#63788c;line-height:1.6;}}
  .sec{{background:var(--card);border:1px solid var(--line);border-radius:20px;padding:16px 18px 17px;
        margin-bottom:12px;}}
  .h{{display:flex;align-items:center;gap:11px;margin-bottom:12px;}}
  .h .ic{{width:48px;height:48px;border-radius:14px;background:#eaf2f8;color:#3d77a7;
          display:flex;align-items:center;justify-content:center;font-size:22px;font-weight:700;}}
  .h .name{{font-size:29px;font-weight:700;letter-spacing:.5px;}}
  .h .n{{margin-left:auto;font-size:15px;color:var(--gold);background:#fbeedb;border-radius:999px;
         padding:5px 14px;font-weight:600;}}
  .line{{font-size:18px;padding:10px 0 0;border-top:1px dashed var(--line);line-height:1.6;margin-top:6px;}}
  .empty{{font-size:17px;color:var(--ink2);background:var(--sunken);border-radius:13px;
          padding:12px 14px;text-align:center;}}
  svg{{display:block;margin:2px 0 6px;}}
  .lg{{display:inline-flex;align-items:center;gap:7px;margin-right:16px;font-size:16px;}}
  .lg i{{width:12px;height:12px;border-radius:3px;display:inline-block;}}
  .foot{{font-size:14px;color:#8a7761;text-align:center;padding:8px 0 0;}}
</style></head><body>
  <div class="head"><div class="hl">
    <div><div class="t1">{title}</div><div class="t2">走势</div></div>
    <div class="clock">{clock}<br>{head_note}</div>
  </div></div>
  {body}
  <div class="foot">数据取自每次出卡时的那一回</div>
</body></html>"""
