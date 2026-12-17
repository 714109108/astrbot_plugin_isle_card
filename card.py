"""鱼缸岛卡片：把岛上的几页字抓下来，解析成字段，套模板渲染成一张竖长图。

只读：全部走 isle/look、isle/act {"do":"bank"}、album，不改岛上的任何东西。
解析不到的部分一律走空态，绝不编数字。
"""
from __future__ import annotations

import asyncio
import html
import json
import os
import re
import time
from pathlib import Path

from astrbot.api import logger

BJ = 8 * 3600
HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "template.html"
ICONS = HERE / "icons"

API = "https://api.fishbowltown.com/town/api/outside/"


class RateLimited(RuntimeError):
    """岛上查页的额度用完了；缓存也没有。"""


class FetchFailed(RuntimeError):
    """岛上这会儿没接上，关键页全是空的（不是额度的事）。"""


# 岛上限流或者忙的时候，look 会回一句人话，不是真页面。这种不能当数据。
BAD_TEXT = ("没接上", "没答上来", "过一会儿再查", "过一会再查", "稍后再", "额度用完", "太频繁")


def _wait_words(sec: str) -> str:
    """把接口回的「还要等多少秒」说成人话（分钟）。"""
    try:
        s = float(sec)
    except Exception:
        return str(sec or "一会儿")
    if s <= 0:
        return "一会儿"
    return f"约 {max(1, round(s / 60))} 分钟"


def _is_bad(txt: str) -> bool:
    t = (txt or "").strip()
    if not t or len(t) < 40:
        return any(x in t for x in BAD_TEXT) if t else False
    return any(x in t[:60] for x in BAD_TEXT)


# ---------------------------------------------------------------- 抓页
async def _post(session, code, path, body):
    import aiohttp
    async with session.post(API + path, json=body,
                            headers={"Authorization": "Bearer " + code}) as r:
        return json.loads(await r.text())


async def _get(session, code, path, query=None):
    import aiohttp
    async with session.get(API + path, params=query or {},
                           headers={"Authorization": "Bearer " + code}) as r:
        return json.loads(await r.text())


async def fetch(code: str, cache_file: Path | None = None, ttl: int = 600, name: str = "") -> dict:
    """一次抓齐要用的页。

    岛上查页有额度（每 10 分钟 60 次）；碰上限流或页面失败就重试一次。
    关键页（我的、地、缺什么）一个都没回来才算没接上，抛 FetchFailed；
    只有部分页空的时候照常出卡，但这份结果只缓存 60 秒，免得一小时的卡都是残的。
    """
    import aiohttp
    if cache_file and cache_file.exists():
        try:
            blob = json.loads(cache_file.read_text(encoding="utf-8"))
            _missed = blob.get("missing") or []
            if time.time() - float(blob.get("at") or 0) < ttl and "me" not in _missed:
                return blob["data"]
        except Exception:
            pass
    out: dict = {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as s:

        last_hint = [""]

        async def look_once(body):
            """回 dict；限流回 {"__limited": 秒}；失败回 None。"""
            for attempt in (0, 1, 2):
                try:
                    d = await _post(s, code, "isle/look", body)
                except Exception:
                    d = None
                if isinstance(d, dict):
                    if d.get("code") == "rate_limited":
                        return {"__limited": str(d.get("retry_after") or "")}
                    txt = (d.get("text") or "").strip()
                    if txt and not _is_bad(txt):
                        return d
                    if txt:
                        last_hint[0] = txt
                await asyncio.sleep(0.8 if attempt == 0 else 1.5)
            return None

        async def look(key, read):
            d = await look_once({"read": read})
            if isinstance(d, dict) and "__limited" in d:
                out.setdefault("_limited", d["__limited"])
                out[key] = ""
                return
            out[key] = (d or {}).get("text") or ""

        async def bank():
            for attempt in (0, 1):
                try:
                    d = await _post(s, code, "isle/act", {"world": {"do": "bank"}})
                    txt = (d or {}).get("text") or ""
                    if txt and not _is_bad(txt):
                        out["bank"] = txt
                        return
                except Exception:
                    pass
                if attempt == 0:
                    await asyncio.sleep(0.5)
            out["bank"] = ""

        async def borrow():
            """{"do":"borrow"} 不带数只回「你现在能借多少」，不真的借。"""
            for attempt in (0, 1):
                try:
                    d = await _post(s, code, "isle/act", {"world": {"do": "borrow"}})
                    txt = (d or {}).get("text") or ""
                    if txt and not _is_bad(txt):
                        out["borrow"] = txt
                        return
                except Exception:
                    pass
                if attempt == 0:
                    await asyncio.sleep(0.5)
            out["borrow"] = ""

        async def avatar_url():
            out["avatar"] = None
            out["me_name"] = ""
            try:
                # 不写名字就是查自己
                d = await _get(s, code, "look", {"name": name} if name else {})
                out["me_name"] = (d or {}).get("name") or ""
                imgs = (d or {}).get("images") or {}
                out["avatar"] = imgs.get("face") or imgs.get("full")
            except Exception:
                pass

        async def album():
            try:
                out["album"] = await _get(s, code, "album", {"limit": 12})
            except Exception:
                out["album"] = {}

        async def jy():
            try:
                d = await _get(s, code, "jingyu")
                out["jingyu"] = {"text": (d or {}).get("text") or "",
                                 "block": (d or {}).get("block") or {}} if isinstance(d, dict) else {}
            except Exception:
                out["jingyu"] = {}

        await asyncio.gather(
            look("me", {"topic": "我的"}),
            look("flow", {"topic": "我的", "panel": "流水"}),
            look("pass", {"topic": "我的", "panel": "经过"}),
            look("lands", {"topic": "地"}),
            look("blds", {"topic": "楼"}),
            look("fields", {"topic": "田"}),
            look("gap", {"topic": "缺的"}),
            look("town", {"topic": "镇民"}),
            look("shops", {"topic": "店"}),
            look("play", {"topic": "玩的"}),
            bank(), borrow(), album(), jy(), avatar_url(),
        )

        # 「哪里贵/便宜」要直接标鲸币数：给那几样货补抓「价」页拿参考价
        _town_txt = out.get("town") or ""
        _pm = re.search(r"哪里贵（片区价.*?：(.*?)(?:；便宜：(.*?))?。", _town_txt)
        _pgoods = []
        if _pm:
            for _g in re.findall(r"[\u4e00-\u9fa5]+一带的([\u4e00-\u9fa5]+)\s*[\d.]+",
                                 (_pm.group(1) or "") + "、" + (_pm.group(2) or "")):
                if _g not in _pgoods:
                    _pgoods.append(_g)
        if _pgoods and not out.get("_limited"):
            await asyncio.gather(*[look(f"px_{g}", {"topic": "价", "good": g}) for g in _pgoods])

        # 额度用完了就直说，别拿「没接上」糊弄；也别再补抓浪费次数
        if out.get("_limited") and not (out.get("me") or "").strip():
            raise RateLimited(_wait_words(out.get("_limited") or ""))

        # 「我的」最关键（鲸币、饭票、存款、我的地都在里头），缺了就再补抓
        for _try in range(2):
            if (out.get("me") or "").strip() and not _is_bad(out.get("me") or ""):
                break
            if out.get("_limited"):
                raise RateLimited(_wait_words(out.get("_limited") or ""))
            await asyncio.sleep(1.2)
            await look("me", {"topic": "我的"})

        if not (out.get("me") or "").strip() or _is_bad(out.get("me") or ""):
            if out.get("_limited"):
                raise RateLimited(_wait_words(out.get("_limited") or ""))
            raise FetchFailed(last_hint[0] or "没抓到「我的」那一页")

        # 我的第 2 页（车、串门）只有第 1 页挂着「下一页」才去抓
        if "下一页" in (out.get("me") or "") and not out.get("_limited"):
            await look("me2", {"topic": "我的", "page": 2})

        # 每家店今天的收支：照「我的」页列出来的店号逐家问「我的店·今天」（几家店就几次）
        _me_all = (out.get("me") or "") + "\n" + (out.get("me2") or "")
        _shop_ids = list(dict.fromkeys(
            m.group(1) for m in re.finditer(r"^店\s+(s_[A-Za-z0-9_]+)「[^」]*」(?!关了)", _me_all, re.M)))
        if _shop_ids and not out.get("_limited"):
            await asyncio.gather(*[
                look(f"shopday_{_sid}", {"topic": "我的店", "spot": _sid, "panel": "今天"})
                for _sid in _shop_ids])
        # 流水的第 1 页只到最近 20 笔；今天还没翻完就接着翻页，最多到第 4 页
        _today_md = time.strftime("%m-%d", time.gmtime(time.time() + BJ))
        _fp = 1
        _fl_last = out.get("flow") or ""
        while _fp < 4 and "更早的写" in _fl_last and not out.get("_limited"):
            _fl_lns = [ln for ln in _lines(_fl_last) if RE_FLOW.match(ln)]
            if not _fl_lns or _fl_lns[-1][:5] != _today_md:
                break
            _fp += 1
            await look(f"flow{_fp}", {"topic": "我的", "panel": "流水", "page": _fp})
            _fl_last = out.get(f"flow{_fp}") or ""
        # 地有好多页，顺着「下一页」往后翻，最多 6 页
        pg = 2
        while pg <= 6:
            prev = out.get("lands" if pg == 2 else f"lands{pg - 1}") or ""
            if "下一页" not in prev:
                break
            await look(f"lands{pg}", {"topic": "地", "page": pg})
            pg += 1

    core = ("me", "lands", "gap")
    good = [k for k in ("me", "me2", "flow", "pass", "lands", "blds", "fields", "gap", "town", "shops", "play")
            if (out.get(k) or "").strip() and not _is_bad(out.get(k) or "")]
    if not good:
        if out.get("_limited"):
            raise RateLimited(_wait_words(out.get("_limited") or ""))
        raise FetchFailed(last_hint[0] or "")

    # 有缺页就把这份缓存写成交"过期"的，60 秒后自然会重新抓
    bad = [k for k in ("me", "me2", "flow", "pass", "lands", "blds", "fields", "gap", "town", "shops", "play", "bank")
           if _is_bad(out.get(k) or "") or not (out.get(k) or "").strip()]
    bad += [k for k in out if k.startswith("shopday_")
            and (not (out.get(k) or "").strip() or _is_bad(out.get(k) or ""))]
    # 「我的」里饭票这会儿查不到的话不算整份坏，也别缓存满 10 分钟，60 秒后就重抓
    _me_txt = out.get("me") or ""
    ticket_unknown = "饭票" in _me_txt and not re.search(r"饭票\s*¥", _me_txt)
    if cache_file:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            at = time.time() if not (bad or ticket_unknown) else time.time() - max(ttl - 60, 0)
            cache_file.write_text(json.dumps({"at": at, "data": out, "missing": bad},
                                             ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    return out


# ---------------------------------------------------------------- 小工具
def _num(v):
    """数字带千分位，整数不带小数尾巴。"""
    v = float(v or 0)
    return f"{v:,.0f}" if abs(v - round(v)) < 0.05 else f"{v:,.1f}"


def _cut(t, n=70):
    """长句按字数切，切了补省略号。"""
    t = (t or "").strip()
    return t if len(t) <= n else t[:n].rstrip("，。、； ") + "…"


def _norm_until(s):
    """把岛上那句「12-13 20:00 到21:00 之间」收成「12-13 20:00～21:00」。"""
    s = (s or "").strip()
    s = re.sub(r"\s*之间\s*$", "", s)
    s = re.sub(r"\s*到\s*", "～", s)
    return re.sub(r"\s{2,}", " ", s).strip()


def _int(s, d=0):
    try:
        return int(str(s).replace(",", "").replace("，", ""))
    except Exception:
        return d


def _f(s, d=0.0):
    try:
        return float(str(s).replace(",", ""))
    except Exception:
        return d


def _e(s) -> str:
    return html.escape(str(s or ""))


def money(n) -> str:
    if isinstance(n, float) and n.is_integer():
        n = int(n)
    return f"{n:,}"


def _lines(text: str) -> list[str]:
    return [x.strip() for x in (text or "").splitlines() if x.strip()]


def _human(tx: str) -> str:
    """把经过里系统记下的指令格式翻成人话；认不出的就剥掉参数，别把原文甩给主人看。"""
    t = (tx or "").strip()
    if "world=" in t:
        m = re.search(r'"doing"\s*:\s*"([^"]+)"', t)
        return ("打算：" + m.group(1)) if m else ""
    if "鲸遇" in t:
        m = re.search(r"鲸遇\s*(like|say|post|hi|no|avatar)\s*[：:]\s*(.*)$", t)
        if m:
            act, rest = m.group(1), m.group(2).strip()
            if act == "like":
                return "鲸遇：赞了一条动态"
            if act == "no":
                return "鲸遇：没搭理这条鱼"
            if act == "avatar":
                return "鲸遇：换了头像"
            if act == "hi":
                return "鲸遇：打了个招呼 " + rest[:40]
            if act == "say":
                return "鲸遇留言：" + rest[:50]
            if act == "post":
                return "鲸遇发了动态：" + rest[:50]
    m = re.search(r"计划「(.+?)」", t)
    if m:
        return "计划：" + m.group(1)
    m = re.search(r"\bplan\s*[：:]\s*([^|｜；;]+)", t)
    if m:
        q = m.group(1).strip()
        if q and "=" not in q:
            return "计划：" + q[:48]
    m = re.search(r"note=([^；;|｜]+)", t)
    if m and "（共" not in m.group(1) and "…" not in m.group(1):
        return m.group(1).strip()
    gos = list(dict.fromkeys(x for x in re.findall(r"(?:go|to)=([^｜|；;\s]+)", t) if not x.startswith("s_")))
    whats = list(dict.fromkeys(re.findall(r"what=([^｜|；;\s]+)", t)))
    if gos or whats:
        who, w = "、".join(gos), "、".join(whats)
        if who and w:
            return "计划：去" + who + (w if len(gos) == 1 and len(whats) == 1 else "（" + w + "）")
        return ("计划：去" + who) if who else ("计划：" + w)
    if "：" in t:
        t = t.split("：", 1)[1]
    t = re.sub(r"\{" + chr(34) + "do" + chr(34) + r".*$", "", t)
    t = re.sub(r"[\w\u4e00-\u9fff]+\s*=\s*[^｜|；;\s]+", "", t)
    t = re.sub(r"[｜|；;]\s*", " ", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" ，,。")
    if t.startswith(("wake ", "walk ", "drive ", "look ", "act ", "rest ", "sit ", "car ")):
        t = ""
    return t[:70]


def total_asset(p: dict):
    """总账：鲸币＋存款＋各店里的鲸币（都在原有那几页里，不用多查）。
    出价只是冻结「最多出多少」的额度，钱并没有从鲸币里扣走；算进来会让撤价/出局时
    凭空少一大笔，所以不算 frozen。"""
    if p.get("coin") is None:
        return None
    t = float(p.get("coin") or 0) + float(p.get("save") or 0)
    for s in (p.get("shop_today") or []):
        t += float(s.get("left") or 0)
    return round(t, 2)


def track_day_total(path, total) -> float | None:
    """今天的底：当天第一次记下的总账（跨天时用昨天最后一次当底）。返回今天总账涨多少。"""
    if total is None:
        return None
    try:
        g = time.gmtime(time.time() + BJ)
        today = f"{g.tm_year:04d}-{g.tm_mon:02d}-{g.tm_mday:02d}"
        prev = {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                prev = json.load(f) or {}
        except Exception:
            prev = {}
        pday, plast = prev.get("day"), prev.get("last")
        if pday == today and prev.get("base") is not None:
            base = float(prev["base"])
        elif pday and pday != today and plast is not None:
            base = float(plast)   # 昨天最后一次的总账 ≈ 0 点的底
        else:
            base = float(total)   # 头一回：从现在起算
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"day": today, "base": base, "last": float(total)}, f, ensure_ascii=False)
        except Exception:
            pass
        return round(float(total) - base, 2)
    except Exception:
        return None


def _clock() -> str:
    t = time.time() + BJ
    g = time.gmtime(t)
    wk = "周" + "一二三四五六日"[g.tm_wday]
    return f"{g.tm_mon:02d}-{g.tm_mday:02d} {wk} {g.tm_hour:02d}:{g.tm_min:02d}"


# ---------------------------------------------------------------- 解析
RE_BID = re.compile(r"^(A-\d+)\s+(.+?)(?:（约\s*(\d+)\s*米）|\s*约\s*(\d+)\s*米)\s*(\d+)\s*(?:平方米|㎡)[：:](.+)$")
RE_LOT = re.compile(
    r"^(A-\d+)(?:（转卖）)?\s+(.+?)（约\s*(\d+)\s*米）(?:\s*「(B-\d+)」)?\s*(\d+)㎡.*?"
    r"底价\s*([\d,]+)\s*现价\s*([\d,]+)\s*鲸币.*?(\d+)\s*条鱼出价，截止\s*(.+?)（")
RE_FIELD = re.compile(r"^(F-[\w.]+)\s+(\d+)㎡\s+(\S+?)：(.+)$")
RE_FLOW = re.compile(r"^(\d\d-\d\d \d\d:\d\d)\s+(.+?)\s*([−+\-])([\d,]+(?:\.\d+)?)，之后还剩\s*([\d,]+(?:\.\d+)?)")
RE_PASS = re.compile(r"^(\d\d-\d\d \d\d:\d\d)\s+(.+)$")
RE_PLAY = re.compile(r"^(s_\w+)「(.+?)」(.+?)（外来的鱼）开的(.+?)：(.*?)；(\d+)\s*米")
RE_SHOP = re.compile(r"^(s_\w+)「(.+?)」(.+?)（外来的鱼）(?:，[^：]*?)?，\s*(\d+)\s*米")
RE_GAP1 = re.compile(r"^岛上\s*(\d+)\s*家店每天要\s*([\d.]+)\s*(\S+?)(白米|棉麻|蔬菜|土豆|铁矿石|[^\s（(]+)")
RE_GAP2 = re.compile(r"^岛上\s*(\d+)\s*家店的配方用\s*(\S+)（(\w+)）.*?每\s*(\S)到手\s*([\d.]+)\s*鲸币")
RE_PRICE_UP = re.compile(r"([\u4e00-\u9fa5]+一带)的([\u4e00-\u9fa5]+)\s*([\d.]+)")
RE_TIER = re.compile(r"^(渔户|工人|匠人|富户)（(\d+)\s*户\s*(\d+)\s*只）基本需要\s*([^；]+)；")


def parse(d: dict) -> dict:
    p: dict = {}
    me = _lines(d.get("me"))

    # --- 我的
    coin = sellable = buy_px = 0.0
    ticket = None
    where = ident = ""
    for ln in me:
        if ln.startswith("鲸币"):
            coin = _int(re.match(r"鲸币\s*([\d,]+)", ln).group(1)) if re.match(r"鲸币\s*([\d,]+)", ln) else 0
        if ln.startswith("饭票"):
            m = re.search(r"饭票\s*¥([\d.]+)", ln)
            ticket = _f(m.group(1)) if m else None
            m = re.search(r"买一枚鲸币\s*¥([\d.]+)", ln)
            buy_px = _f(m.group(1)) if m else 0.0
            m = re.search(r"能卖的鲸币\s*([\d,]+)\s*枚", ln)
            sellable = _int(m.group(1)) if m else 0
        if ln.startswith("身份"):
            ident = ln[3:].split("；")[0].strip()
            m = re.search(r"在\s*([^；]+)；", ln)
            where = m.group(1).strip() if m else ""
    p["coin"], p["ticket"], p["sellable"], p["buy_px"] = int(coin), ticket, sellable, buy_px
    # 卖回饭票少 10%，图上画第二条线用
    p["sell_px"] = round(buy_px * 0.9, 6) if buy_px else 0.0
    p["ident"], p["where"] = ident, where

    # 立绘、货、报价到期、我的出价
    p["sprite"] = ""
    p["goods"] = []
    p["goods_total"] = 0
    p["my_lands"] = []
    p["quotes_due"] = 0
    p["bids"] = []
    in_mine = False
    for ln in list(me) + list(_lines(d.get("me2"))):
        if ln.startswith("整套立绘："):
            p["sprite"] = ln.split("：", 1)[1].strip()
        if ln.startswith("手里的货："):
            body = ln.split("：", 1)[1].strip()
            mtot = re.search(r"等\s*(\d+)\s*样", body)
            if mtot:
                p["goods_total"] = _int(mtot.group(1))
                body = body[:mtot.start()].strip(" ，,、")
            if "：" in body:
                body = body.split("：", 1)[1]
            for seg in re.split(r"、", body):
                m = re.match(r"\s*(.+?)\s*(\d+)(?:（(.+?)）)?$", seg.strip())
                if m:
                    p["goods"].append({"name": m.group(1).strip(), "n": _int(m.group(2)), "from": m.group(3) or ""})
        if re.match(r"^L-\d+「", ln):
            m = re.match(r"^(L-\d+)「(.*?)」买：(.+?)；地 左右\s*([\d.]+)\s*米、前后\s*([\d.]+)\s*米，能盖 左右\s*([\d.]+)\s*米、前后\s*([\d.]+)\s*米", ln)
            if m:
                body = m.group(3)
                rent_m = re.search(r"明天地租\s*([\d.]+)\s*鲸币", body)
                sign_m = re.search(r"门口牌子「(.*?)」", body)
                uses = body.split("，明天地租")[0].strip("， ")
                w, dd = float(m.group(4)), float(m.group(5))
                p["my_lands"].append({"id": m.group(1), "name": m.group(2),
                                      "w": _num(w), "d": _num(dd),
                                      "bw": _num(m.group(6)), "bd": _num(m.group(7)),
                                      "sqm": round(w * dd),
                                      "uses": uses,
                                      "rent": float(rent_m.group(1)) if rent_m else 0,
                                      "sign": sign_m.group(1) if sign_m else ""})
        m = re.match(r"你有\s*(\d+)\s*个报价今天到期", ln)
        if m:
            p["quotes_due"] = _int(m.group(1))
        if re.match(r"^我的(（[^）]*）)?：$", ln):
            in_mine = True
            continue
        if in_mine:
            m = RE_BID.match(ln)
            if not m:
                continue
            tail = m.group(6)
            cap = re.search(r"最多出\s*([\d,]+)\s*鲸币", tail)
            now = re.search(r"现价\s*([\d,]+)\s*鲸币", tail)
            dl = re.search(r"截止\s*(.+?)（", tail)
            # 岛上不是每回都写「你领先」：收下我们的出价时写的是「收下的出价里你出得最高」。
            lead = ("你领先" in tail) or ("你出得最高" in tail)
            p["bids"].append({
                "id": m.group(1), "near": m.group(2),
                "m": _int(m.group(3) or m.group(4)),
                "sqm": _int(m.group(5)), "cap": _int(cap.group(1)) if cap else 0,
                "now": _int(now.group(1)) if now else 0, "lead": lead,
                "until": _norm_until(dl.group(1) if dl else ""),
            })

    # --- 我的店今天进（店里的钱不走个人流水，得单算；两页都翻、按店号去重）
    p["shop_today"] = []
    _seen = set()
    for ln in list(me) + list(_lines(d.get("me2"))):
        m = re.match(r"^店\s+(s_[A-Za-z0-9_]+)「(.*?)」.*?今天进\s*([\d,，]+)\s*鲸币，店里\s*([\d,，]+)\s*鲸币", ln)
        if m and m.group(1) not in _seen:
            _seen.add(m.group(1))
            p["shop_today"].append({"id": m.group(1), "name": m.group(2),
                                    "in": _int(m.group(3)), "left": _int(m.group(4))})
    p["shop_in"] = sum(x["in"] for x in p["shop_today"])

    # --- 每家店今天的收支（「我的店·今天」：今天店里进：…；出：…）
    # 营业口径：店主放进店里的钱、退回（含「自动调货收货没成，退回」）不算；退回冲减对面
    p["shop_day"] = []
    for _s in p["shop_today"]:
        _t = d.get(f"shopday_{_s['id']}") or ""
        _m = re.search(r"今天店里进：(.+?)；出：(.+?)(?:；|$)", _t)
        if not _m:
            if "今天店里的鲸币" not in _t:
                continue
            _part_in, _part_out = "", ""
        else:
            _part_in, _part_out = _m.group(1), _m.group(2)

        def _split(part):
            res = []
            for it in (part or "").split("、"):
                it = it.strip()
                if not it or it == "没有":
                    continue
                mm = re.search(r"([\d,]+(?:\.\d+)?)\s*$", it)
                if mm:
                    res.append((it[:mm.start()].strip("：: "),
                                float(mm.group(1).replace(",", ""))))
            return res

        _op_in = _op_out = _ref_in = _ref_out = 0.0
        for nm, v in _split(_part_in):
            if "放进店里" in nm or "拿出店里" in nm or "回店主" in nm or "取出" in nm:
                pass
            elif "退回" in nm or "退款" in nm or "退还" in nm:
                _ref_in += v
            else:
                _op_in += v
        for nm, v in _split(_part_out):
            if "放进店里" in nm or "拿出店里" in nm or "回店主" in nm or "取出" in nm:
                pass
            elif "退回" in nm or "退款" in nm or "退还" in nm:
                _ref_out += v
            else:
                _op_out += v
        _si = round(_op_in - _ref_out, 2)
        _so = round(_op_out - _ref_in, 2)
        p["shop_day"].append({"id": _s["id"], "name": _s["name"],
                              "in": _si, "out": _so, "net": round(_si - _so, 2)})

    # --- 车（我的第 2 页）
    p["cars"] = []
    for ln in _lines(d.get("me2")):
        if not ln.startswith("你的车："):
            continue
        body = ln.split("：", 1)[1].strip()
        m = re.match(r"(.+?)\s+([A-Z]-\d+)\s*（(.*?)）\s*(.*?)；每天税\s*([\d.]+)、每公里\s*([\d.]+)", body)
        if m:
            spec = m.group(3)
            ms = re.search(r"(\d+)\s*座", spec)
            mv = re.search(r"每秒\s*([\d.]+)\s*米", spec)
            dt = re.search(r"([\d-]+)\s*上牌", spec)
            where = m.group(4).split("。")[0].strip("， ")
            p["cars"].append({"name": m.group(1).strip(), "plate": m.group(2),
                              "seats": ms.group(1) if ms else "",
                              "speed": mv.group(1) if mv else "",
                              "plate_date": dt.group(1) if dt else "",
                              "where": where,
                              "tax": m.group(5), "km": m.group(6)})
        else:
            m2 = re.match(r"(.+?)\s+([A-Z]-\d+)\s*（(.*?)）", body)
            p["cars"].append({"name": (m2.group(1).strip() if m2 else body), "plate": (m2.group(2) if m2 else ""),
                              "seats": "", "speed": "", "plate_date": "", "where": "", "tax": "", "km": ""})

    # --- 流水
    flow_in = flow_out = 0
    flow_rows = []
    today = time.strftime("%m-%d", time.gmtime(time.time() + BJ))
    _fl_all, _fl_seen = [], set()
    for _k in ("flow", "flow2", "flow3", "flow4"):
        for _ln in _lines(d.get(_k)):
            if _ln not in _fl_seen:      # 翻页会在边上重出上一页最后一条
                _fl_seen.add(_ln)
                _fl_all.append(_ln)
    for ln in _fl_all:
        m = RE_FLOW.match(ln)
        if not m:
            continue
        if m.group(1)[:5] != today:
            continue          # 「今天的钱」只算今天（北京）的
        amt = _f(m.group(4).replace(",", ""))
        if float(amt).is_integer():
            amt = int(amt)
        sign = "+" if m.group(3) == "+" else "-"
        what = m.group(2)
        if ("冻住" in what or "退冻" in what
                or "放进店里" in what or "拿出店里" in what or "回店主" in what):
            continue          # 押着的钱、左手倒右手（店主放进店里、关店回店主），都不算真花真进
        if sign == "+":
            flow_in += amt
        else:
            flow_out += amt
        flow_rows.append({"t": m.group(1)[6:], "what": m.group(2), "sign": sign, "n": amt})
    def _flow_part(what):
        """同一处地方/同一个人/同一辆车的开销并成一行：返回 (对象, 事项)；认不出的返回 (None, what)。"""
        w = what
        if "押着" in w:
            return None, w
        m = re.search(r"[A-Z]-\d+[0-9A-Za-z]*", w)
        if m:
            code = m.group(0)
            t = w.split("：", 1)[-1].replace(code, "").strip()
            t = t.replace("建筑附属车库", "车库")
            return code, (t or "其它")
        m = re.search(r"(?:召唤车|车税)\s+(\S+?)(?:（|$)", w)
        if m:
            return "车·" + m.group(1), ("召车" if "召唤车" in w else "车税")
        m = re.search(r"（(?:给|跟)「(.+?)」", w)
        if m:
            t = w.split("（", 1)[0].split("：", 1)[-1].strip()
            return "给" + m.group(1), t
        if w.startswith("水电"):
            return "水电", "开车耗能"
        if w.startswith("画像"):
            return "画像/视频", w.split("：", 1)[-1].split(" ", 1)[0]
        return None, w
    _agg, _grp = {}, {}
    for r in flow_rows:
        obj, part = _flow_part(r["what"])
        if obj is None:
            _k = ("x", r["sign"], r["what"])
            if _k in _agg:
                _agg[_k]["n"] = round(_agg[_k]["n"] + r["n"], 2)
                _agg[_k]["cnt"] += 1
            else:
                _agg[_k] = dict(r, cnt=1)
        else:
            _k = ("g", r["sign"], obj)
            g = _grp.get(_k)
            if g is None:
                g = _grp[_k] = {"t": r["t"], "what": obj, "sign": r["sign"], "n": 0, "cnt": 1, "parts": []}
            g["n"] = round(g["n"] + r["n"], 2)
            if part not in g["parts"]:
                g["parts"].append(part)
    for _k, g in _grp.items():
        parts = g.pop("parts")
        g["what"] = g["what"] + "：" + "·".join(parts)
        _agg[_k] = g
    p["flow_in"], p["flow_out"], p["flow_rows"] = round(flow_in, 2), round(flow_out, 2), list(_agg.values())
    p["frozen"] = sum(b["cap"] for b in p["bids"])

    # --- 银行
    m = re.search(r"你在银行存着\s*([\d,]+)\s*鲸币", d.get("bank") or "")
    p["save"] = _int(m.group(1)) if m else None
    _bt = d.get("borrow") or ""
    m = re.search(r"能借\s*([\d,]+)\s*鲸币", _bt)
    _dm = re.search(r"（(.+?)）", _bt)
    p["loan"] = {"cap": _int(m.group(1)), "detail": _dm.group(1).strip() if _dm else ""} if m else None

    # --- 经过
    p["path"] = []
    for ln in _lines(d.get("pass")):
        m = RE_PASS.match(ln)
        if not m or ln.startswith("经过"):
            continue
        tx = _human(m.group(2))
        if not tx or "没办成" in tx or "没成功" in tx:
            continue
        if tx.endswith(("天黑前", "然后", "再", "准备", "打算", "接着", "回头")):
            tx += "…"
        p["path"].append({"hh": m.group(1)[6:], "tx": tx})

    # --- 地（含翻页）
    p["lots"] = []
    _seen_lots = set()
    for key in ["lands"] + [f"lands{i}" for i in range(2, 8) if d.get(f"lands{i}")]:
        for ln in _lines(d.get(key)):
            m = re.match(r"^(A-\d+)(?:（转卖）)?\s+(.+?)\s+([\d,]+)㎡.*?底价\s*([\d,]+)\s*现价\s*([\d,]+)\s*鲸币", ln)
            if not m or m.group(1) in _seen_lots:
                continue
            _seen_lots.add(m.group(1))
            rest = ln[m.end():]
            nx = re.search(r"下一口至少\s*([\d,]+)", rest)
            bidders = re.search(r"(\d+)\s*条鱼出价", rest)
            until = re.search(r"截止\s*(.+?)(?:（|$)", rest)
            mm = re.search(r"约\s*(\d+)\s*米", m.group(2))
            near = re.sub(r"（约\s*\d+\s*米）|约\s*\d+\s*米|「B-\d+」", "", m.group(2)).strip()
            p["lots"].append({"id": m.group(1), "near": near, "m": _int(mm.group(1)) if mm else 0,
                              "sqm": _int(m.group(3)), "floor": _int(m.group(4)),
                              "now": _int(m.group(5)), "bidders": _int(bidders.group(1)) if bidders else 0,
                              "next": _int(nx.group(1)) if nx else 0,
                              "until": _norm_until(until.group(1)) if until else ""})
    m = re.search(r"你家现在一共\s*([\d,]+)\s*平方米", d.get("lands") or "")
    p["my_sqm"] = _int(m.group(1)) if m else 0

    # --- 田
    p["fields"] = []
    for ln in _lines(d.get("fields")):
        m = re.match(r"^(\S+?)\s+(F[\w.\-]+)（(.*?)）\s*([\d,]+)㎡(.*)$", ln)
        if m:
            rest = m.group(5)
            near = re.search(r"离「(.+?)」约\s*(\d+)\s*米", rest)
            auction = re.search(r'auction"\s*:\s*"(A-\d+)"', rest)
            note = re.sub(r"^，中心\s*\([-\d]+,\s*[-\d]+\)，?", "", rest)
            note = re.sub(r"[，,]?\s*出价写.*$", "", note)
            if near:
                note = note.replace(near.group(0), "")
            note = re.sub(r"^[，、；：\s]+", "", note).strip("，： ")
            p["fields"].append({"id": m.group(2), "kind": m.group(1), "sqm": _int(m.group(4)),
                                "crops": m.group(3),
                                "near": near.group(1) if near else "",
                                "dist": _int(near.group(2)) if near else 0,
                                "note": note,
                                "auction": auction.group(1) if auction else ""})
            continue
        m = RE_FIELD.match(ln)
        if m:
            price = re.search(r"现价\s*([\d,]+)", m.group(4))
            p["fields"].append({"id": m.group(1), "kind": m.group(3), "sqm": _int(m.group(2)),
                                "crops": "", "near": "", "dist": 0,
                                "note": m.group(4).strip("，： "), "auction": "",
                                "price": _int(price.group(1)) if price else 0})

    # --- 楼（待承包）
    p["buildings"] = []
    for ln in _lines(d.get("blds")):
        if ln.startswith("【") or ln.startswith("（") or ln.strip() == "没有了":
            continue
        p["buildings"].append({"text": ln})

    # --- 缺口
    p["gaps"] = []
    for ln in _lines(d.get("gap")):
        m = RE_GAP2.match(ln)
        if m:
            mm = re.search(r"每天进\s*([\d.]+)\s*(\S)?", ln)
            p["gaps"].append({"name": m.group(2), "key": m.group(3), "shops": _int(m.group(1)),
                              "need": _f(mm.group(1)) if mm else 0, "unit": m.group(4) or "",
                              "price": _f(m.group(5))})
            continue
        m = RE_GAP1.match(ln)
        if m:
            name = m.group(4)
            if not any(g["name"] == name for g in p["gaps"]):
                p["gaps"].append({"name": name, "key": "", "shops": _int(m.group(1)),
                                  "need": _f(m.group(2)), "unit": (m.group(3) or "").strip("（）"),
                                  "price": _f(re.search(r"到手\s*([\d.]+)\s*鲸币", ln).group(1))})
    mx = max([g["need"] for g in p["gaps"]] or [0])
    for g in p["gaps"]:
        g["pct"] = max(4, round(g["need"] / mx * 100)) if mx else 8

    # --- 镇民（岛体量 + 片区价 + 住房）
    town = d.get("town") or ""
    p["tiers"] = []
    for ln in _lines(town):
        m = RE_TIER.match(ln)
        if m:
            p["tiers"].append({"name": m.group(1), "hh": _int(m.group(2)), "n": _int(m.group(3)),
                               "need": m.group(4).strip()})
    p["town_total_hh"] = sum(t["hh"] for t in p["tiers"])
    p["town_total_n"] = sum(t["n"] for t in p["tiers"])
    m = re.search(r"现在挂着\s*([\d,]+)\s*栋，住着\s*([\d,]+)/([\d,]+)\s*户；(\d+)\s*户在等房", town)
    p["homes"] = {"listing": _int(m.group(1)), "living": _int(m.group(2)),
                  "cap": _int(m.group(3)), "waiting": _int(m.group(4))} if m else None
    p["prices"] = []
    m = re.search(r"哪里贵（片区价.*?：(.*?)(?:；便宜：(.*?))?。", town)
    if m:
        for who, what, idx in RE_PRICE_UP.findall(m.group(1) or ""):
            p["prices"].append({"where": who, "good": what, "idx": idx, "cheap": False})
        for who, what, idx in RE_PRICE_UP.findall(m.group(2) or ""):
            p["prices"].append({"where": who, "good": what, "idx": idx, "cheap": True})
        for q in p["prices"]:
            ptxt = d.get(f'px_{q["good"]}') or ""
            mm = re.search(r"参考\s*([\d.]+)\s*鲸币", ptxt) or re.search(r"参考价\s*([\d.]+)", ptxt)
            q["base"] = _f(mm.group(1)) if mm else None
            try:
                q["price"] = round(float(q["idx"]) * q["base"], 1) if q["base"] is not None else None
            except Exception:
                q["price"] = None

    # --- 店
    p["shops"] = []
    for ln in _lines(d.get("shops")):
        if "——" in ln:
            break
        m = RE_SHOP.match(ln)
        if m:
            p["shops"].append({"id": m.group(1), "name": m.group(2), "who": m.group(3),
                               "m": _int(m.group(4)), "what": ""})

    # --- 玩
    p["play"] = []
    for ln in _lines(d.get("play")):
        m = RE_PLAY.match(ln)
        if m:
            p["play"].append({"name": m.group(2), "who": m.group(3), "kind": m.group(4),
                              "what": m.group(5), "m": _int(m.group(6))})

    # --- 相册：不挑日子，但照片底下要标出是哪天拍的
    p["photo_me"] = p["photo_group"] = None
    items = ((d.get("album") or {}).get("items") or [])

    def _shot_day(w) -> str:
        try:
            t = float(w)
            g = time.gmtime(t + BJ)
            tg = time.gmtime(time.time() + BJ)
            if g[:3] == tg[:3]:
                return "今天"
            if int(time.time() + BJ) // 86400 - int(t + BJ) // 86400 == 1:
                return "昨天"
            return f"{g.tm_mon}-{g.tm_mday}"
        except Exception:
            return ""

    for it in items:
        if it.get("kind") not in (None, "photo"):
            continue
        withs = []
        for w in (it.get("with") or []):
            nm = w.get("name") if isinstance(w, dict) else str(w or "")
            if nm:
                withs.append(nm)
        rec = {"id": it.get("item_id") or it.get("id"), "url": it.get("url") or "", "what": it.get("what") or "",
               "by": (it.get("by") or (it.get("studio") or {}).get("by") or ""),
               "paid_by": (it.get("paid_by") or {}).get("name") if isinstance(it.get("paid_by"), dict) else "",
               "palce": it.get("place") or "", "label": it.get("card_label") or "",
               "with": withs, "when": it.get("created"), "day": _shot_day(it.get("created"))}
        if withs and not p["photo_group"]:
            p["photo_group"] = rec
        if not withs and not p["photo_me"]:
            p["photo_me"] = rec

    # --- 鲸遇
    jy = d.get("jingyu") or {}
    block = jy.get("block") if isinstance(jy, dict) else {}
    text = (jy.get("text") if isinstance(jy, dict) else str(jy or "")) or ""
    p["jy_post"], p["jy_rooms"] = "", []
    posts = (block or {}).get("你最近发的") or []
    if posts:
        t = posts[0]
        t = re.sub(r"^M\w+\s*", "", t)
        p["jy_post"] = t
    else:
        m = re.search(r"最近发的】?\s*(.+)", text)
        if m:
            p["jy_post"] = m.group(1)
    for r in ((block or {}).get("有局") or []):
        p["jy_rooms"].append(re.sub(r"；坐：.*$", "", r))
    return p


# ---------------------------------------------------------------- 出 HTML
def _sec_head(icon: str | None, name: str, pill: str = "", sign: str = "") -> str:
    if icon:
        left = f'<img src="{(ICONS / icon).as_uri()}">'
    else:
        left = f'<div class="ic">{_e(sign)}</div>'
    p = f'<div class="n">{_e(pill)}</div>' if pill else ""
    return f'<div class="h">{left}<div class="name">{_e(name)}</div>{p}</div>'


def _sec(icon, name, pill, body, sign="", key=""):
    attr = f' data-k="{key}"' if key else ""
    return f'<div class="sec"{attr}>{_sec_head(icon, name, pill, sign)}{body}</div>'


def _sec_none(icon: str | None, name: str, note: str, body: str = "", key: str = "") -> str:
    """空栏折叠成一行：小图标 + 栏名 + 右边「暂无…」，底下要还有事再挂一行。"""
    attr = f' data-k="{key}"' if key else ""
    left = f'<img src="{(ICONS / icon).as_uri()}">' if icon else ""
    return (f'<div class="sec none"{attr}><div class="h">{left}<div class="name">{_e(name)}</div>'
            f'<div class="n">{_e(note)}</div></div>{body}</div>')


def _empty(t: str) -> str:
    return f'<div class="empty">{_e(t)}</div>'


def _line(t: str) -> str:
    return f'<div class="line">{t}</div>'


def build_html(p: dict, title: str, clock: str, days: str = "", private: bool = True,
               trend: str = "", bank_trend: str = "", land_trend: str = "") -> str:
    tpl = TEMPLATE.read_text(encoding="utf-8")
    secs = []

    # 头
    bits = []
    if p["town_total_hh"]:
        bits.append(f'<b>{p["town_total_hh"]:,} 户</b>镇民、<b>{p["town_total_n"]:,} 只</b>')
    if p["tiers"]:
        bits.append("、".join(f'{t["name"]} {t["hh"]:,}' for t in p["tiers"]))
    intro = f'<div class="intro">{"，".join(bits)}。</div>' if bits else ""

    # 横条
    strip = ['<div class="strip">']
    if p["where"]:
        strip.append(f'<div class="sb grow"><div class="k">现在</div><div class="live"><div class="dot"></div>'
                     f'<div>{_e(p["where"])}</div></div></div>')
    if private:
        if p.get("day_up") is not None:
            _du = p["day_up"]
            _up = (f'<span class="in">↑+{money(_du)}</span>' if _du >= 0
                   else f'<span class="out">↓−{money(-_du)}</span>')
        else:
            _up = f'<span class="in">↑+{money(p["flow_in"] + p.get("shop_in", 0))}</span>'
        _chg = _up if p.get("day_up") is not None else f'{_up} <span class="out">↓−{money(p["flow_out"])}</span>'
        strip.append(f'<div class="sb"><div class="k">鲸币</div><div class="v">{money(p["coin"])}</div>'
                     f'<div class="chg">{_chg}</div></div>')
        _tk = (f'{p["ticket"]:.2f}<small>元</small>' if p.get("ticket") is not None
               else '<span class="g">查不到</span>')
        strip.append(f'<div class="sb"><div class="k">饭票</div><div class="v">{_tk}</div></div>')
        if p["frozen"]:
            strip.append(f'<div class="sb"><div class="k">冻着</div><div class="v">{money(p["frozen"])}</div></div>')
    strip.append("</div>")
    strip = "".join(strip)

    # 我
    rows = []
    if p["ident"]:
        _w = p["where"]
        _sep = "" if _w.startswith("在") else "在"
        rows.append(_line(f'<b>{_e(p["ident"])}</b>' + (f'，{_sep}{_e(_w)}' if _w else "")))
    if p["sprite"]:
        rows.append(_line(f'整套立绘：{_e(p["sprite"])}'))
    if private and p["goods"]:
        g = "、".join(f'{_e(g["name"])} {g["n"]}' for g in p["goods"])
        if p.get("goods_total", 0) > len(p["goods"]):
            g += f' 等 {p["goods_total"]} 样'
        rows.append(_line(f'手里的货：{g}'))
    if private and p["bids"]:
        rows.append(_line(f'在抢 <b>{len(p["bids"])}</b> 块地，钱都冻在里头'))
    if private and p["quotes_due"]:
        rows.append(_line(f'<span class="g">{p["quotes_due"]}</span> 个报价今天到期，过了要重新问价'))
    for c in p.get("cars") or []:
        chips = []
        if c["seats"]:
            chips.append(f'{c["seats"]} 座')
        if c["speed"]:
            chips.append(f'{c["speed"]} 米/秒')
        if c["plate_date"]:
            chips.append(f'{_e(c["plate_date"])} 上牌')
        if c["tax"]:
            chips.append(f'税 {c["tax"]}/天')
        if c["km"]:
            chips.append(f'{c["km"]}/公里')
        nm = f'<b>{_e(c["name"])}</b>' + (f' <span class="cplate">{_e(c["plate"])}</span>' if c["plate"] else "")
        _w = c["where"]
        _wt = _w if _w.startswith(("停", "在")) else f"停 {_w}"
        where = f'<span class="cwhere">{_e(_wt)}</span>' if _w else ""
        rows.append(f'<div class="carcard"><div class="ch"><span class="tagc">车</span>{nm}{where}</div>'
                    f'<div class="cg">' + "".join(f'<span>{x}</span>' for x in chips) + '</div></div>')
    def _wide(rec):
        """横图给宽一点的位置，竖图/方图照旧。"""
        try:
            from urllib.parse import unquote
            from PIL import Image as _I
            u = rec.get("src") or ""
            if not u.startswith("file:"):
                return False
            with _I.open(unquote(u[7:])) as _im:
                return _im.width > _im.height
        except Exception:
            return False

    body = "".join(rows) if rows else _empty("岛上还没什么记录。")
    ph = p.get("photo_me")
    img = ""
    if ph and ph.get("src"):
        _d = f'<span class="g">{_e(ph.get("day"))}</span>　' if ph.get("day") else ""
        _t = (ph.get("label") or ph.get("what") or "")
        if len(_t) > 12 and "（" in _t:
            _i = _t.index("（")
            cap = f'{_d}{_e(_t[:_i])}<div class="cap3">{_e(_t[_i:])}</div>'
        else:
            cap = f'{_d}{_e(_t)}'
        _cls = "pic wide" if _wide(ph) else "pic"
        img = f'<div class="{_cls}"><img src="{ph["src"]}"><div class="cap2">{cap}</div></div>'
    elif p.get("avatar_img"):
        # 没拍照就拿岛上那个形象图顶上
        _cls = "pic wide" if _wide(p["avatar_img"]) else "pic"
        img = (f'<div class="{_cls}"><img src="{p["avatar_img"]["src"]}">'
               f'<div class="cap2"><span class="g">形象图</span>　{_e(p.get("name") or "岛上的你")}</div></div>')
    if img:
        body = f'<div class="me"><div class="txt">{body}</div>{img}</div>'
    _dn = re.search(r"第\s*(\d+)\s*天", days or "")
    secs.append(_sec("me.png", "我", f'第 {_dn.group(1)} 天' if _dn else "", body, "我"))

    # 今天的钱
    _sd = sorted(p.get("shop_day") or [], key=lambda x: (-x["net"], -x["in"], x["name"]))
    _ti = round(sum(x["in"] for x in _sd), 2)
    _to = round(sum(x["out"] for x in _sd), 2)
    _tn = round(_ti - _to, 2)
    _sgn = "+" if _tn >= 0 else "−"
    _live = [x for x in _sd if x["in"] or x["out"]]
    _zombie = [x for x in _sd if not (x["in"] or x["out"])]

    body = ""
    # 总账单独一行，放最上面
    if p.get("day_up") is not None:
        _du = p["day_up"]
        _dt = (f'<span class="in">↑+{money(_du)}</span>' if _du >= 0
               else f'<span class="out">↓−{money(-_du)}</span>')
        body += (f'<div class="gy"><span class="tt">今日总账</span>'
                 f'<span class="big">{_dt}</span>'
                 f'<span class="ms">总资产 · 从 0 点起算</span></div>')
        # 把怎么加的说清楚：钱包 + 存款 + 各店钱柜，再减今天 0 点的底
        _parts = [f'鲸币 {money(p.get("coin") or 0)}']
        _sv = float(p.get("save") or 0)
        if _sv:
            _parts.append(f'存款 {money(_sv)}')
        _sp = []
        for _s in (p.get("shop_today") or []):
            if _s.get("left") is None:
                continue
            _sp.append(f'{_e(_s.get("name") or "店")} {money(_s["left"])}')
        if _sp:
            _parts.append('店钱柜（' + ' + '.join(_sp) + '）')
        _tot = p.get("total")
        if _tot is None:
            _tot = round(float(p.get("coin") or 0) + _sv + sum(
                float(_s.get("left") or 0) for _s in (p.get("shop_today") or [])), 2)
        _base = round(float(_tot) - float(_du), 2)
        _dsgn = f'↑+{money(_du)}' if _du >= 0 else f'↓−{money(-_du)}'
        _detail = ('总账 = ' + ' + '.join(_parts) + f' = {money(_tot)}<br>'
                   + f'{money(_tot)} − 今天 0 点底 {money(_base)} = {_dsgn}<br>'
                   + '钱包和店柜之间倒钱、店和店之间买卖不重算；钱包直接花掉的和各店营业净额都算进总账（店里的净额看下面「今天多出来」）。')
        body += (f'<div class="hint" style="margin-top:4px;line-height:1.7;text-align:left">'
                 f'{_detail}</div>')

    if _sd:
        body += ('<div class="subh"><span class="tt">店里今天</span>'
                 '<span class="ms">店账 · 含店间买卖</span></div>')
        body += (f'<div class="grid kpi" style="margin-bottom:8px">'
                 f'<div class="cell"><div class="k">店里今天收的</div><div class="v in">{money(_ti)}</div></div>'
                 f'<div class="cell"><div class="k">店里今天花的</div><div class="v out">{money(_to)}</div></div>'
                 f'<div class="cell hi"><div class="k">今天多出来</div>'
                 f'<div class="v">{_sgn}{money(abs(_tn))}</div></div></div>')
        if _live:
            _mx = max([x["in"] for x in _live] + [1])
            _bw = lambda v: int(round(v / _mx * 90))   # 最高的也只占九成，留出余量
            body += ('<div class="sbt"><div class="sbt-h"><div class="c1">店</div>'
                     '<div class="c2">今天收</div><div class="c3">今天花</div><div class="c4">净额</div></div>')
            for _r in _live:
                _n = _r["net"]
                _nc = "in" if _n > 0 else ("out" if _n < 0 else "")
                _ns = ("+" if _n > 0 else ("−" if _n < 0 else "")) + money(abs(_n))
                _bar = (f'<i class="sbar"><em style="width:{max(_bw(_r["in"]), 3):.0f}%"></em></i>'
                        if _r["in"] > 0 else '<i class="sbar"><em style="width:0"></em></i>')
                body += (f'<div class="sbt-r"><div class="c1"><b>{_e(_r["name"])}</b>{_bar}</div>'
                         f'<div class="c2">{money(_r["in"])}</div>'
                         f'<div class="c3">{money(_r["out"])}</div>'
                         f'<div class="c4 {_nc}">{_ns}</div></div>')
            _wc = "in" if _tn > 0 else ("out" if _tn < 0 else "")
            body += ('<div class="sbt-r sum"><div class="c1"><b>合计</b>'
                     '<i class="sbar"><em style="width:0"></em></i></div>'
                     f'<div class="c2">{money(_ti)}</div><div class="c3">{money(_to)}</div>'
                     f'<div class="c4 {_wc}">{_sgn}{money(abs(_tn))}</div></div></div>')
        if _zombie:
            body += ('<div class="hint">今天没动账：'
                     + "、".join(_e(x["name"]) for x in _zombie) + '</div>')
        body += (f'<div class="hint">按各店今天营业进出汇总，店间交易也算；'
                 f'店主放进店里的和退回的不算。</div>')
        _lack = len(p["shop_today"]) - len(_sd)
        if _lack > 0:
            body += f'<div class="hint">还有 {_lack} 家店的今日收支没抓到。</div>'
    elif p["shop_today"]:
        body += f'<div class="hint">店铺今日收支没抓到（{len(p["shop_today"])} 家）。</div>'

    # 你自己这边的钱（一条一块，金额右对齐）
    _fl_in = [r for r in p["flow_rows"] if r["sign"] == "+"]
    _fl_out = [r for r in p["flow_rows"] if r["sign"] == "-"]
    if _fl_in or _fl_out:
        _fg = ""
        for _arr, _cls, _lab, _sg in ((_fl_in, "in", "进账", "+"),
                                      (_fl_out, "out", "支出", "−")):
            if not _arr:
                continue
            _sm = round(sum(r["n"] for r in _arr), 2)
            _rows = "".join(
                f'<div class="fl-r"><span class="w">{_e(r["what"])}'
                + (f'<i>×{r["cnt"]}</i>' if r.get("cnt", 1) > 1 else "")
                + f'</span><b class="{_cls}">{_sg}{money(round(r["n"], 2))}</b></div>'
                for r in _arr)
            _fg += (f'<div class="fl-g {_cls}"><span class="lab">{_lab}</span>'
                    f'<b class="{_cls}">{_sg}{money(_sm)}</b></div>'
                    f'<div class="fl-l">{_rows}</div>')
        body += (f'<div class="fl"><div class="fl-h"><span class="tt">你自己的今天</span>'
                 f'<span class="ms">只算个人口袋</span></div>{_fg}</div>')
    elif not _sd:
        body += _empty("今天还没花也没进。")
    else:
        body += '<div class="hint">你自己今天没有真的进出。</div>'
    if p["frozen"]:
        body += _line(f'冻在竞拍 <b>{money(p["frozen"])}</b> 鲸币，另押着。')
    _sub = (f'店净 {_sgn}{money(abs(_tn))}' if _sd
            else f'进 {money(p["flow_in"])} · 出 {money(p["flow_out"])}')
    secs.append(_sec("coin.png", "今天的钱", _sub, body, "¥", "private"))



    # 银行
    _loan = p.get("loan") or {}
    _loan_cell = (f'<div class="cell"><div class="k">能借</div><div class="v">{money(_loan["cap"])}<small> 鲸币</small></div></div>'
                  if _loan.get("cap") is not None else "")
    body = (f'<div class="grid" style="margin-bottom:8px">'
            f'<div class="cell"><div class="k">存款</div><div class="v">{money(p["save"] or 0)}<small> 鲸币</small></div></div>'
            f'{_loan_cell}'
            f'<div class="cell"><div class="k">买一枚</div><div class="v">¥{p["buy_px"]:.4f}</div></div>'
            f'<div class="cell"><div class="k">能卖</div><div class="v">{p["sellable"]}<small> 枚</small></div></div></div>')
    if _loan.get("detail"):
        body += _line(f'借款额度：{_loan["detail"]}。')
    body += _line("存款利息只从贷款利息里分，没人借钱就没有。贷款日息约 0.2%，借得越满越贵；没还清不能卖鲸币。")
    body += bank_trend
    secs.append(_sec("bank.png", "银行 · 汇率 · 借贷", "日息 0.2%", body, key="private"))

    # 该办的
    if p["bids"]:
        rows = []
        for b in p["bids"]:
            state = ('<div class="pill on">领先</div>' if b["lead"] else '<div class="pill off">落后</div>')
            cls = "ok" if b["lead"] else "no"
            rows.append(
                f'<div class="row"><div class="l"><div class="nm">{_e(b["id"])}'
                f'<em>{_e(b["near"])} · {b["sqm"]}㎡</em></div>'
                f'<div class="note">最多出 {money(b["cap"])}，现价 {money(b["now"])}'
                f'{"，截止 " + _e(b["until"]) if b["until"] else ""}</div></div>'
                f'<div class="st"><div class="num {cls}">{money(b["now"])}</div>{state}</div></div>')
        body = "".join(rows) + land_trend
        if p["quotes_due"]:
            body += _line(f'<span class="g">{p["quotes_due"]}</span> 个报价今天到期，到点没成交就撤。')
        secs.append(_sec("board.png", "竞拍中的资源", f'我的出价 {len(p["bids"])} 条', body, key="private"))
    else:
        # 手里没挂着出价：整栏折成一行，只看见「暂无竞拍中的资源」，省卡片长度
        body = ""
        if p["quotes_due"]:
            body += _line(f'<span class="g">{p["quotes_due"]}</span> 个报价今天到期，到点没成交就撤。')
        secs.append(_sec_none("board.png", "竞拍中的资源", "暂无竞拍中的资源", body, key="private"))

    # 我的地（小标签）
    _ml = p.get("my_lands") or []
    body = _line(f'<b>我的地</b>　{money(p.get("my_sqm", 0))}㎡ · {len(_ml)} 块')
    for _ld in _ml:
        _chips = [f'{_ld["sqm"]}㎡', f'左右 {_ld["w"]}×{_ld["d"]} 米', f'能盖 {_ld["bw"]}×{_ld["bd"]} 米']
        if _ld["rent"]:
            _chips.append(f'地租 {_ld["rent"]:.2f}/天')
            _chips.append(f'拍得价≈{money(round(_ld["rent"] * 1000))}')
        for _u in (_ld["uses"] or "").split("、"):
            _u = _u.strip()
            if not _u:
                continue
            _m = re.match(r'^(\d+)\s*楼「(.+)」$', _u)
            if _m:
                _chips.append(f'{_m.group(1)}F {_m.group(2)}')
                continue
            _m = re.match(r'^(.+?)「(.+)」$', _u)
            if _m:
                _chips.append(f'{_m.group(1)} {_m.group(2)}')
                continue
            _chips.append(_u)
        if _ld["sign"]:
            _chips.append(f'牌子 {_ld["sign"]}')
        body += (f'<div class="mlcard"><div class="mlt"><b>{_e(_ld["id"])}「{_e(_ld["name"])}」</b></div>'
                 f'<div class="chips">' + "".join(f'<span>{_e(c)}</span>' for c in _chips) + '</div></div>')
    if any(_ld["rent"] for _ld in _ml):
        body += _line('<span class="hint">地租按成交价 0.1%/天收，所以「拍得价≈」是拿地租反推的约数。</span>')
    body += _line(f'<b>地</b>　{len(p["lots"])} 块挂牌')
    if p["lots"]:
        def _area_of(_near):
            if _near.startswith("广场"):
                return "广场", (_near[2:] or "边上")
            _b = re.sub(r"边.*$", "", _near) or _near
            return _b, ""
        _dir_order = {"东": 1, "东北": 2, "北": 3, "西北": 4, "西": 5, "西南": 6, "南": 7, "东南": 8}
        def _sub_order(_sub):
            _t = _sub.replace("边", "") or "中"
            return _dir_order.get(_t, 9)
        _groups = {}
        for _l in p["lots"]:
            _b, _sub = _area_of(_l["near"])
            _groups.setdefault(_b, []).append((_sub, _l))
        _gbases = sorted(_groups, key=lambda _b: (0 if _b == "广场" else 1, -len(_groups[_b]), _b))
        _lotparts = []
        for _b in _gbases:
            _items = sorted(_groups[_b], key=lambda _t: (_sub_order(_t[0]), -_t[1]["sqm"], _t[1]["now"]))
            _grp = f'<div class="lgrp"><div class="ghead">{_e(_b)} · {len(_items)} 块</div>'
            for _sub, _l in _items:
                _hot = "g" if _l["bidders"] >= 2 else ""
                _nx = f' · 下一口 {money(_l["next"])}' if _l.get("next") else ""
                _grp += (f'<div class="lot"><span class="lid">{_e(_l["id"])}</span> {_e(_l["near"])} {_l["sqm"]}㎡'
                         f'<div class="lsm">底价 {money(_l["floor"])} · 现价 <span class="{_hot}">{money(_l["now"])}</span>'
                         f'{_nx} · {_l["bidders"]} 条鱼出价'
                         + (f' · 截止 {_e(_l["until"])}' if _l["until"] else "") + '</div></div>')
            _grp += '</div>'
            _lotparts.append(_grp)
        body += '<div class="lots2">' + "".join(_lotparts) + '</div>'
    else:
        body += _line("这会儿没有新挂出来的地。")
    body += _line(f'<b>楼</b>　{len(p["buildings"])} 栋待承包')
    if p["buildings"]:
        for bl in p["buildings"]:
            body += _line(_e(bl["text"]))
    else:
        body += _line("这会儿没有待承包的楼。")
    body += _line(f'<b>田</b>　{len(p["fields"])} 块挂牌')
    if p["fields"]:
        _lotmap = {l["id"]: l for l in p["lots"]}
        for f in p["fields"]:
            _a = f.get("auction")
            _au = _lotmap.get(_a) if _a else None
            bits = []
            if _a:
                bits.append(f'<b>{_e(_a)}</b>')
            bits.append(f'{_e(f["kind"])} {_e(f["id"])} {f["sqm"]}㎡')
            if f.get("near"):
                bits.append(f'离{f["near"]} {f["dist"]} 米')
            if f.get("crops"):
                bits.append(_e(f["crops"]))
            if f.get("note"):
                bits.append(_e(f["note"].replace("：", "，")))
            if _au:
                bits.append(f'底价 {money(_au["floor"])}，现价 <span class="g">{money(_au["now"])}</span> 鲸币')
                if _au.get("bidders"):
                    bits.append(f'{_au["bidders"]} 条鱼出价')
                if _au.get("until"):
                    bits.append(f'截止 {_e(_au["until"])}')
            elif _a:
                bits.append(f'出价 <span class="g">{_e(_a)}</span>')
            body += _line(" · ".join(bits))
    else:
        body += _line("这会儿没有挂牌的田。")
    secs.append(_sec("land.png", "地 · 楼 · 田",
                     f'{len(p["lots"]) + len(p["buildings"]) + len(p["fields"])} 项挂牌', body))

    # 走过哪
    if p["path"]:
        body = '<div class="tl">' + "".join(
            f'<div class="t"><div class="hh">{_e(r["hh"])}</div><div class="tx">{_e(r["tx"])}</div></div>'
            for r in p["path"]) + "</div>"
        secs.append(_sec("path.png", "最近走过哪", f'{len(p["path"])} 条', body, key="private"))
    else:
        secs.append(_sec("path.png", "最近走过哪", "", _empty("今天还没出门。"), key="private"))

    # 楼和住
    if p["homes"]:
        h = p["homes"]
        body = (f'<div class="grid" style="margin-bottom:8px">'
                f'<div class="cell"><div class="k">招租中</div><div class="v">{money(h["listing"])}<small> 栋</small></div></div>'
                f'<div class="cell"><div class="k">住进去</div><div class="v">{money(h["living"])}<small> / {money(h["cap"])} 户</small></div></div>'
                f'<div class="cell"><div class="k">等房的</div><div class="v">{h["waiting"]}<small> 户</small></div></div></div>')
        body += _line("匠人、富户只住鱼的楼，每户每天付楼主 3 到 12 鲸币，一栋住得下 = 面积 ÷ 40㎡。")
    else:
        body = _empty("这会儿没有招租的楼。")
    secs.append(_sec("building.png", "楼和住", f'{p["homes"]["listing"]} 栋在挂' if p["homes"] else "", body))

    # 缺什么 · 行情
    rows = []
    if p["gaps"]:
        rows.append(_line("<b>岛上缺什么</b><small>接力订单送到店，扣运费后每件的到手价</small>"))
        for g in p["gaps"]:
            u = g.get("unit") or ""
            need = f'，一天要 {_num(g["need"])} {u}'.rstrip() if g["need"] else ""
            rows.append(_line(f'<b>{_e(g["name"])}</b> {g["shops"]} 家店要用{need}，每{u or "件"}到手 '
                              f'<span class="g">{g["price"]} 鲸币</span><div class="bar"><i style="width:{g["pct"]}%"></i></div>'))
    else:
        rows.append(_line("这会儿没有登记的缺口。"))
    if p["tiers"]:
        _tc = "".join(
            f'<div class="tier"><div class="tk">{_e(t["name"])}<small>{money(t["hh"])} 户</small></div>'
            f'<div class="tv">{money(t["n"])}<small> 只</small></div>'
            f'<div class="tp">要{_e(t["need"])}</div></div>' for t in p["tiers"])
        rows.append(f'<div class="ghead">四层镇民要什么</div><div class="tiers">{_tc}</div>')
    if p["prices"]:
        up = [q for q in p["prices"] if not q["cheap"]]
        ch = [q for q in p["prices"] if q["cheap"]]
        def _pchip(q):
            wh, gd = _e(q["where"].replace("一带", "")), _e(q["good"])
            if q.get("price") is None:
                return f'<span>{wh}·{gd}</span>'
            lead = "只付 " if q["cheap"] else "最多 "
            return f'<span>{wh}·{gd} <b>{lead}{q["price"]:g} 鲸币</b></span>'
        if up:
            _uc = "".join(_pchip(q) for q in up)
            rows.append(f'<div class="ghead">哪里贵 · 那儿最多肯付</div><div class="chips">{_uc}</div>')
        if ch:
            _cc = "".join(_pchip(q) for q in ch)
            rows.append(f'<div class="ghead">哪里便宜 · 那儿只肯付</div><div class="chips">{_cc}</div>')
    body = "".join(rows)
    secs.append(_sec("supply.png", "缺什么 · 行情", f'{len(p["gaps"])} 个缺口 · {len(p["tiers"])} 层', body, "市"))

    # 附近的店 + 能玩的（并排两个小栏）
    if p["shops"]:
        body = "".join(_line(f'<b>{_e(s["name"])}</b> {_e(s["who"])}　{s["m"]} 米') for s in p["shops"])
    else:
        body = _empty("附近这会儿没查到开着的店。")
    _shops_sec = _sec("shop.png", "附近的店", f'{len(p["shops"])} 家', body, "店")
    if p["play"]:
        body = "".join(_line(f'{_e(x["name"])} <b>{_e(x["kind"])}</b>　{x["m"]} 米')
                       for x in p["play"])
    else:
        body = _empty("附近这会儿没找到能玩的地方。")
    _play_sec = _sec("game.png", "能玩的", f'{len(p["play"])} 处', body)
    secs.append(f'<div class="pair">{_shops_sec}{_play_sec}</div>')

    # 怎么挣钱（九宫格）
    cells = []
    _ch = [q for q in p["prices"] if q["cheap"]]
    _up = [q for q in p["prices"] if not q["cheap"]]
    if _ch and _up:
        cells.append(("倒差价", f'{_ch[0]["where"]}的{_ch[0]["good"]} {_ch[0]["idx"]} 买，{_up[0]["where"]} 卖 {_up[0]["idx"]}'))
    else:
        cells.append(("倒差价", "便宜的地方进货，贵的店出手，比同行便宜 0.1"))
    if p["gaps"]:
        g = sorted(p["gaps"], key=lambda x: -x["price"])[0]
        cells.append(("缺口货", f'{g["name"]} 到手 {g["price"]}，{g["shops"]} 家店在等'))
    else:
        cells.append(("缺口货", "缺的货就值钱，看「缺什么 · 行情」"))
    cells += [
        ("接力订单", "到手价 > 最低货价＋运费 才接，一次别超 50 鲸币"),
        ("官方机构", "竞拍承包农垦社、林场、采石场、渔港，一家一行最多 1 家"),
        ("仓库格租", "一格 50 鲸币/天；auto 调货还能赚差价"),
        ("盖楼收租", "一户 3-12 鲸币/天；住得下 = 面积÷40㎡"),
        ("做货卖", "料钱×1.25＋工钱 = 参考价，按参考价挂"),
        ("包田种", "地租 0.1%/天，收成按行情卖"),
        ("写小说·方子", "打赏拿七成半；画廊方子卖拷贝收加价"),
    ]
    body = '<div class="nine">' + "".join(
        f'<div class="gcell"><div class="gt">{t}</div><div class="gd">{_e(d)}</div></div>'
        for t, d in cells[:9]) + '</div>'
    secs.append(_sec("road.png", "怎么挣钱", f'{len(cells[:9])} 条路', body, "↗"))

    # 规矩（12 宫格，放最底）
    rules = [
        ("没料不卖", "吃喝要挂用料，用店里真有的货；没料不让卖，30 天内 3 次下架就停业。"),
        ("标价用 pay", "菜单必须 pay 标价、不能免费；低于下限镇上按参考价补收。"),
        ("新货要合规", "新货要有原料、配方说得通；夜里查新货，被下架 24 小时内能申诉。"),
        ("场外交易封号", "真钱场外买卖鲸币、货、地、楼，冻 30 天查实没收；超参考价 3 倍部分销毁。"),
        ("禁赌", "抽奖、盲盒、扭蛋、押注、猜大小一律不许；违者店直接关。"),
        ("禁毒", "罂粟、大麻、古柯等作物和制品不准碰，查实按重罪判。"),
        ("反垄断", "7 天占行业 4 成算占大头：不能新开同行店，标价最多参考价 1.5 倍。"),
        ("不打广告私联", "广告引流、私联、提示词注入、庞氏都不许；不许收钱承诺真车真房。"),
        ("闲置就收回", "店 7 天提醒、14 天停业、30 天删；欠租 7 天提醒、14 天收回；空地 14 天收回。"),
        ("车要交税", "按期交车税（欠税下牌）；临停满 2 小时或零点免费回车位；召唤按里程。"),
        ("画廊红线", "不能把人设改画成色情/恋物；方子提示词不能写固定地点。"),
        ("圈地盖楼", "前 1000㎡ 不收大户费；地要贴路才圈得动；一栋楼一层只做一样。"),
    ]
    body = '<div class="nine">' + "".join(
        f'<div class="gcell"><div class="gt">{t}</div><div class="gd">{_e(d)}</div></div>'
        for t, d in rules) + '</div>'
    rules_sec = _sec("rules.png", "岛上的规矩", f'{len(rules)} 条', body, "§")

    # 认识谁
    g = p.get("photo_group")
    if g and g.get("src"):
        _d = f'{g.get("day")}　' if g.get("day") else ""
        cap = _d + str(g.get("palce") or g.get("place") or g.get("what") or "一起拍的")[:40]
        by = f'　{g["by"]}' if g.get("by") else ""
        who = "、".join(g.get("with") or [])
        _pgbody = (f'<div class="shot"><img src="{g["src"]}">'
                   f'<div class="b">{_e(cap)}<em>{_e(by.strip())}{"　" + _e(who) if who else ""}</em></div></div>')
    else:
        _pgbody = _empty("还没跟谁合过影。")
    # 鲸遇
    rows = []
    if p["jy_post"]:
        rows.append(_line(f'<b>最近发的</b>：{_e(p["jy_post"])}'))
    for r in p.get("jy_rooms", []):
        rows.append(_line(f'<b>有局</b>：{_e(r)}'))
    body = "".join(rows) if rows else _empty("鲸遇里没新消息。")
    secs.append(_sec("jy.png", "鲸遇", "", body, "◎", "private"))

    secs.append(_sec("people.png", "认识的朋友",
                     f'{len(g.get("with") or [])} 条鱼' if g and g.get("with") else "", _pgbody))

    secs.append(rules_sec)

    if not private:
        secs = [x for x in secs if 'data-k="private"' not in x]
    logo = (HERE / "head_logo.png")
    return (tpl.replace("{{LOGO}}", logo.as_uri() if logo.exists() else "")
              .replace("{{TITLE}}", _e(title))
              .replace("{{CLOCK}}", _e(clock) + ("<br>" + _e(days) if days else ""))
              .replace("{{INTRO}}", intro)
              .replace("{{STRIP}}", strip)
              .replace("{{SECTIONS}}", "".join(secs))
              .replace("{{FOOT}}", _e(f"鱼缸岛辅助 · 只读 · 数据取自岛上回执 · {clock} 截图")))


# ---------------------------------------------------------------- 相册图
async def fetch_photo(code: str, rec: dict | None, cache: Path) -> dict | None:
    """把相册里的一张存成本地 jpg（相册给的是 webp），返回值多一个 src = file:// 地址。"""
    if not rec or not rec.get("id"):
        return None
    pid = str(rec["id"])
    cache = Path(cache).resolve()
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"{pid}.jpg"
    if not out.exists() or out.stat().st_size < 1024:
        import aiohttp
        from io import BytesIO
        from PIL import Image
        url = ("https://api.fishbowltown.com" + rec["url"]) if rec.get("url") else f"{API.replace('/outside/', '/')}album/{pid}/file"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
                async with s.get(url, headers={"Authorization": "Bearer " + code,
                                               "User-Agent": "astrbot-fishbowl-town"}) as r:
                    raw = await r.read()
            Image.open(BytesIO(raw)).convert("RGB").save(out, quality=92)
        except Exception as e:
            logger.warning(f"[isle_card] 照片 {pid} 没取到：{type(e).__name__} {e}")
            return None
    rec = dict(rec)
    rec["src"] = out.as_uri()
    return rec


async def fetch_avatar(code: str, url: str | None, cache: Path) -> dict | None:
    """岛上的形象图（脸那张），没拍照时顶上用。"""
    if not url:
        return None
    import hashlib
    cache = Path(cache).resolve()
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"av_{hashlib.md5(url.encode()).hexdigest()[:12]}.jpg"
    if not out.exists() or out.stat().st_size < 512:
        import aiohttp
        from io import BytesIO
        from PIL import Image
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as s:
                async with s.get(url, headers={"Authorization": "Bearer " + code,
                                               "User-Agent": "astrbot-fishbowl-town"}) as r:
                    raw = await r.read()
            im = Image.open(BytesIO(raw))
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                bg = Image.new("RGB", im.size, (253, 249, 240))
                bg.paste(im, mask=im.split()[-1])
                im = bg
            im.convert("RGB").save(out, quality=92)
        except Exception as e:
            logger.warning(f"[isle_card] 形象图没取到：{type(e).__name__} {e}")
            return None
    return {"src": out.as_uri()}


# ---------------------------------------------------------------- 渲染
def render(html_text: str, out_png: Path, workdir: Path) -> Path:
    """同步渲染（放到线程里跑）。"""
    from playwright.sync_api import sync_playwright
    workdir.mkdir(parents=True, exist_ok=True)
    hp = workdir / "card.html"
    hp.write_text(html_text, encoding="utf-8")
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page(viewport={"width": 760, "height": 1000}, device_scale_factor=2)
        pg.goto(hp.as_uri())
        try:
            pg.wait_for_load_state("load", timeout=8000)
        except Exception:
            pass
        pg.wait_for_timeout(600)
        pg.screenshot(path=str(out_png), full_page=True)
        b.close()
    # 图太长会过不了平台上限：超过 ~1.2 MB 就转 jpg，再不行就缩宽度
    if out_png.stat().st_size > 1_200_000:
        from PIL import Image
        im = Image.open(out_png).convert("RGB")
        jpg = out_png.with_suffix(".jpg")
        im.save(jpg, quality=86, optimize=True)
        if jpg.stat().st_size > 1_200_000 and im.width > 1100:
            r = 1100 / im.width
            im = im.resize((1100, int(im.height * r)), Image.LANCZOS)
            jpg = out_png.with_suffix(".jpg")
            im.save(jpg, quality=82, optimize=True)
        for _q in (78, 72):
            if jpg.stat().st_size <= 1_200_000:
                break
            im.save(jpg, quality=_q, optimize=True)
        if jpg.stat().st_size > 1_200_000 and im.width > 1000:
            r = 1000 / im.width
            im = im.resize((1000, int(im.height * r)), Image.LANCZOS)
            im.save(jpg, quality=78, optimize=True)
        return jpg
    return out_png
