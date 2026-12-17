"""鱼缸岛卡片 · AstrBot 插件

在私聊或群里发 /岛卡，就把鱼在鱼缸岛上的近况渲染成一张竖长图。
只读：不动岛上的任何东西（唯一的一次写是 isle/act {"do":"bank"} 只查余额，不扣钱）。

接入码：优先用本插件配置里的 code；没填就自动去读「鱼缸小镇」插件的配置。
一条号上有多条鱼的，在配置「鱼」里一行写一条：名字:fbo_xxx。
"""
from __future__ import annotations

import asyncio
import datetime
import json
import time
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import Image, Plain
from astrbot.api.star import Context, Star, StarTools

from . import card, chart, history

PLUGIN = "astrbot_plugin_isle_card"
FISHBOWL = "astrbot_plugin_fishbowl_town"

# /岛卡、岛卡、小鱼岛卡、卡片、islandcard，后面可以跟参数：走势、全部、名字、序号
PATTERN = r"^/(?:[^\s岛]{0,12}岛卡|卡片|islandcard)\s*(?P<arg>\S{0,20})\s*$"
TREND_WORDS = {"走势", "曲线", "趋势", "trend", "chart"}
ALL_WORDS = {"全部", "所有", "all"}


def _find_code() -> str:
    """先找鱼缸小镇插件的接入码（同一台机器上多半已经填好了）。"""
    try:
        data = Path(StarTools.get_data_dir())
        candidates = [
            data.parent.parent / "config" / f"{FISHBOWL}_config.json",
            data.parent / "config" / f"{FISHBOWL}_config.json",
        ]
        for p in dict.fromkeys(candidates):
            if not p.exists():
                continue
            cfg = json.loads(p.read_text(encoding="utf-8-sig"))
            code = (cfg.get("code") or "").strip()
            if code:
                return code
    except Exception as e:
        logger.debug(f"[isle_card] 读鱼缸小镇接入码失败：{e}")
    return ""


def _bj_now() -> time.struct_time:
    return time.gmtime(time.time() + card.BJ)


def _hhmm_now() -> str:
    g = _bj_now()
    return f"{g.tm_hour:02d}:{g.tm_min:02d}"


def _today() -> str:
    g = _bj_now()
    return f"{g.tm_year:04d}-{g.tm_mon:02d}-{g.tm_mday:02d}"


def _in_span(hhmm: str, span: str) -> bool:
    """span 写成 23:00-08:00，跨零点也认。"""
    span = (span or "").strip()
    if "-" not in span:
        return False
    a, b = [x.strip() for x in span.split("-", 1)]
    if not a or not b:
        return False
    return (a <= hhmm < b) if a <= b else (hhmm >= a or hhmm < b)


class IsleCardPlugin(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = config or {}
        self.data = Path(StarTools.get_data_dir())
        (self.data / "photos").mkdir(parents=True, exist_ok=True)
        (self.data / "work").mkdir(parents=True, exist_ok=True)
        (self.data / "cache").mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self._state_file = self.data / "cache" / "state.json"
        self._hist = self.data / "cache" / "history.jsonl"
        self._state = self._load_state()
        self._task: asyncio.Task | None = None
        try:  # 探针：确认插件真的被 AstrBot 加载了
            (self.data / "loaded.txt").write_text(time.strftime("%H:%M:%S"), encoding="utf-8")
        except Exception:
            pass
        try:
            self._task = asyncio.create_task(self._tick_loop())
        except Exception as e:
            logger.warning(f"[isle_card] 定时器没起来：{e}")

    async def terminate(self):
        if self._task:
            self._task.cancel()

    # ------------------------------------------------------------ 配置小工具
    def _cfg(self, k, d=None):
        v = self.config.get(k, d)
        return d if v is None or (isinstance(v, str) and not v.strip()) else v

    def _private(self) -> bool:
        v = self._cfg("show_private", False)
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on")
        return bool(v)

    def _title(self) -> str:
        return str(self._cfg("title", "鱼缸岛"))

    def _day_text(self) -> str:
        """入住第几天：按配置里的 start_date 算，没填就不显示天数。"""
        s = str(self._cfg("start_date", "")).strip()
        if not s:
            return ""
        try:
            parts = [int(x) for x in s.replace("/", "-").replace(".", "-").split("-")]
            start = datetime.date(parts[0], parts[1], parts[2])
        except Exception:
            logger.warning(f"[isle_card] start_date 格式不对：{s}（要写成 2026-12-12）")
            return ""
        g = _bj_now()
        today = datetime.date(g.tm_year, g.tm_mon, g.tm_mday)
        n = (today - start).days + 1
        return f"第 {n} 天" if n >= 1 else ""

    def _fishes(self) -> list[tuple[str, str]]:
        """[(名字, 接入码)]。配置里没写就退回单条。"""
        raw = str(self._cfg("fish", "")).strip()
        out: list[tuple[str, str]] = []
        for ln in raw.replace(",", "\n").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            if ":" in ln or "：" in ln:
                name, code = ln.replace("：", ":").split(":", 1)
                name, code = name.strip(), code.strip()
            else:
                name, code = "", ln
            if code:
                out.append((name or f"第{len(out) + 1}条", code))
        if not out:
            code = str(self._cfg("code", "")).strip() or _find_code()
            if code:
                out.append(("", code))
        return out

    def _default_code(self) -> str:
        fishes = self._fishes()
        return fishes[0][1] if fishes else ""

    def _pick(self, arg: str) -> tuple[str, str] | None:
        fishes = self._fishes()
        if not fishes:
            return None
        arg = (arg or "").strip()
        if not arg:
            return fishes[0]
        if arg.isdigit():
            i = int(arg) - 1
            return fishes[i] if 0 <= i < len(fishes) else None
        for name, code in fishes:
            if name and (name == arg or name in arg or arg in name):
                return (name, code)
        return None

    # ------------------------------------------------------------ 出图
    async def build(self, code: str | None = None, tag: str = "") -> Path:
        code = code or self._default_code()
        if not code:
            raise RuntimeError("没找到鱼缸小镇的接入码。到插件配置里填 code，或者先装好鱼缸小镇插件。")
        async with self._lock:
            cache = self.data / "cache" / f"pages-{code[-8:]}.json"
            fish_name = self._name_of(code)
            raw = await card.fetch(code, cache, int(self._cfg("cache_sec", 600)), name=fish_name)
            p = card.parse(raw)
            photos = self.data / "photos"
            p["name"] = fish_name or raw.get("me_name") or ""
            p["total"] = card.total_asset(p)
            try:
                p["day_up"] = card.track_day_total(self.data / "cache" / f"day-{code[-8:]}.json", p["total"])
            except Exception as e:
                logger.debug(f"[isle_card] 总账的底没记成：{e}")
                p["day_up"] = None
            p["photo_me"] = await card.fetch_photo(code, p.get("photo_me"), photos)
            p["photo_group"] = await card.fetch_photo(code, p.get("photo_group"), photos)
            # 今天没拍照，就拿岛上的形象图顶上；连形象图都没有就不放图
            p["avatar_img"] = None
            if not (p.get("photo_me") or {}).get("src"):
                p["avatar_img"] = await card.fetch_avatar(code, raw.get("avatar"), photos)
            if str(self._cfg("trend_on", True)).lower() not in ("false", "0", "off"):
                try:
                    history.record(self._hist, p, tag=tag or code[-6:])
                except Exception as e:
                    logger.debug(f"[isle_card] 留档失败：{e}")
            bank_trend = land_trend = ""
            if str(self._cfg("trend_on", True)).lower() not in ("false", "0", "off"):
                try:
                    days = int(self._cfg("trend_days", 7))
                    rows = history.load(self._hist, days=days, step_min=30)
                    daily = history.daily(self._hist, days=days)
                    bank_trend = chart.build_rate(daily, days=days)
                    land_trend = chart.build_lands(rows)
                except Exception as e:
                    logger.debug(f"[isle_card] 走势那段没做出来：{e}")
            day_text = self._day_text()
            head_note = f"眼下这一页 · {day_text}" if day_text else "眼下这一页"
            html_text = card.build_html(p, self._title(), card._clock(), head_note,
                                        private=self._private(),
                                        bank_trend=bank_trend, land_trend=land_trend)
            out = self.data / "work" / f"isle-card-{int(time.time())}.png"
            final = await asyncio.to_thread(card.render, html_text, out, self.data / "work")
            self._trim()
            return final

    async def build_trend(self, code: str | None = None) -> Path:
        code = code or self._default_code()
        if not code:
            raise RuntimeError("没找到鱼缸小镇的接入码。")
        rows = history.load(self._hist, days=int(self._cfg("trend_days", 30)), step_min=20)
        daily = history.daily(self._hist, days=int(self._cfg("trend_days", 30)))
        html_text = chart.build_html(rows, daily, self._title(), card._clock(),
                                     head_note=f"走势 · {self._day_text()}" if self._day_text() else "走势",
                                     private=self._private())
        out = self.data / "work" / f"isle-trend-{int(time.time())}.png"
        final = await asyncio.to_thread(card.render, html_text, out, self.data / "work")
        self._trim()
        return final

    def _name_of(self, code: str) -> str:
        for n, c in self._fishes():
            if c == code:
                return n
        return ""

    def _trim(self, keep: int = 8) -> None:
        try:
            files = sorted((self.data / "work").glob("isle-*"), key=lambda f: f.stat().st_mtime)
            for f in files[:-keep]:
                f.unlink(missing_ok=True)
        except Exception:
            pass

    # ------------------------------------------------------------ 指令
    @filter.regex(PATTERN)
    async def isle_card_named(self, event: AstrMessageEvent):
        async for item in self._run(event):
            yield item

    async def _run(self, event: AstrMessageEvent):
        import re as _re
        m = _re.match(PATTERN, (event.message_str or "").strip())
        arg = (m.group("arg") if m else "").strip()
        self._remember_session(event)

        # 走势
        if arg.lower() in TREND_WORDS:
            try:
                png = await self.build_trend()
            except card.RateLimited as e:
                yield event.plain_result(f"岛上查页的额度用完了（{str(e) or '一会儿'}前不能查），等会儿再看。")
                return
            except card.FetchFailed as e:
                yield event.plain_result(f"岛上这会儿没答上来（{str(e) or '忙'}），过一会儿再发一次。")
                return
            except Exception as e:
                yield event.plain_result(f"走势图没做出来：{e}")
                return
            yield event.image_result(str(png))
            return

        # 全部
        if arg.lower() in ALL_WORDS:
            fishes = self._fishes()
            if len(fishes) <= 1:
                yield event.plain_result("配置里只有一条鱼，直接发 /岛卡 就行。")
            handled = False
            for name, code in fishes:
                try:
                    png = await self.build(code, tag=name or code[-6:])
                except card.RateLimited as e:
                    yield event.plain_result(f"{name or '默认'}：额度用完了（{str(e) or '一会儿'}前不能查）。")
                    continue
                except card.FetchFailed as e:
                    yield event.plain_result(f"{name or '默认'}：岛上这会儿没答上来（{str(e) or '忙'}）。")
                    continue
                except Exception as e:
                    yield event.plain_result(f"{name or '默认'}：卡片没做出来：{e}")
                    continue
                yield event.image_result(str(png))
                handled = True
            if not handled and len(fishes) <= 1:
                return
            return

        # 指定某条鱼 / 默认
        if arg:
            hit = self._pick(arg)
            if not hit:
                fishes = self._fishes()
                # 只有一条鱼的时候别啰嗦，认不出来的就当没说，直接出默认那张
                if len(fishes) > 1:
                    names = "、".join(f"{n}({i + 1})" for i, (n, _) in enumerate(fishes))
                    yield event.plain_result(f"没找到「{arg}」。配置里现在有：{names}。"
                                             f"看走势发 /岛卡走势，全看发 /岛卡全部。")
                    return
                code = None
            else:
                code = hit[1]
        else:
            code = None
        try:
            png = await self.build(code)
        except card.RateLimited as e:
            yield event.plain_result(f"岛上查页的额度这会儿用完了（{str(e) or '一会儿'}内不能查），等会儿再发一次。")
            return
        except card.FetchFailed as e:
            yield event.plain_result(f"岛上这会儿没答上来（{str(e) or '忙'}），过一会儿再发一次。")
            return
        except Exception as e:
            yield event.plain_result(f"卡片没做出来：{e}")
            return
        yield event.image_result(str(png))

    # ------------------------------------------------------------ 定时
    def _remember_session(self, event: AstrMessageEvent) -> None:
        try:
            self._state["last_umo"] = event.unified_msg_origin
            self._save_state()
        except Exception:
            pass

    def _load_state(self) -> dict:
        try:
            return json.loads(self._state_file.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_state(self) -> None:
        try:
            self._state_file.write_text(json.dumps(self._state, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception as e:
            logger.debug(f"[isle_card] 状态没存上：{e}")

    def _target(self) -> str:
        t = str(self._cfg("push_to", "")).strip()
        return t or str(self._state.get("last_umo") or "")

    async def _push(self, png: Path, note: str = "") -> bool:
        umo = self._target()
        if not umo:
            logger.warning("[isle_card] 没有可以发的会话，先在任何会话里发一次 /岛卡")
            return False
        try:
            chain = [Plain(note)] if note else []
            chain.append(Image(file=str(png)))
            await self.context.send_message(umo, MessageChain(chain))
            return True
        except Exception as e:
            logger.warning(f"[isle_card] 发不出去：{e}")
            return False

    async def _tick_loop(self) -> None:
        await asyncio.sleep(20)
        while True:
            try:
                await self._tick_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"[isle_card] 定时器这一步出错：{type(e).__name__} {e}")
            await asyncio.sleep(30)

    async def _tick_once(self) -> None:
        hhmm, today = _hhmm_now(), _today()
        st = self._state

        # 1 报时
        times = [t.strip() for t in str(self._cfg("report_times", "")).replace("，", ",").split(",") if t.strip()]
        sent = st.setdefault("sent", {})
        for t in times:
            key = f"{today} {t}"
            if t == hhmm and not sent.get(key):
                try:
                    png = await self.build(tag="报时")
                except Exception as e:
                    logger.debug(f"[isle_card] 报时出图失败：{e}")
                    continue
                if await self._push(png):
                    sent[key] = int(time.time())
                    self._save_state()

        # 2 提醒
        if not str(self._cfg("remind", False)).lower() in ("1", "true", "yes", "on"):
            return
        gap_min = int(self._cfg("check_min", 30) or 30)
        last = int(st.get("last_check") or 0)
        if time.time() - last < gap_min * 60:
            return
        code = self._default_code()
        if not code:
            return
        try:
            raw = await card.fetch(code, self.data / "cache" / f"pages-{code[-8:]}.json",
                                   max(int(self._cfg("cache_sec", 600)), gap_min * 60))
            p = card.parse(raw)
        except card.RateLimited:
            return
        except Exception as e:
            logger.debug(f"[isle_card] 提醒查页失败：{e}")
            return
        st["last_check"] = int(time.time())
        msgs = self._diff(p)
        self._save_state()
        if not msgs:
            return
        if self._quiet():
            pend = st.setdefault("pending", [])
            pend.extend(msgs)
            st["pending"] = pend[-6:]
            self._save_state()
            return
        cnt = st.setdefault("alert_cnt", {})
        n = int(cnt.get(today, 0))
        if n >= int(self._cfg("alert_max", 3) or 3):
            return
        text = "；".join(msgs)
        umo = self._target()
        if not umo:
            return
        try:
            await self.context.send_message(umo, MessageChain([Plain(text)]))
            cnt[today] = n + 1
            self._save_state()
        except Exception as e:
            logger.debug(f"[isle_card] 提醒没发出去：{e}")

    def _quiet(self) -> bool:
        span = str(self._cfg("quiet_hours", "23:00-08:00"))
        return _in_span(_hhmm_now(), span)

    def _diff(self, p: dict) -> list[str]:
        """跟上一份比，挑出值得喊的。封顶被顶最先喊。"""
        st = self._state
        prev = st.get("snap") or {}
        cur = {
            "coin": int(p.get("coin") or 0),
            "frozen": int(p.get("frozen") or 0),
            "bids": {b["id"]: {"now": b["now"], "cap": b["cap"], "lead": b["lead"]} for b in (p.get("bids") or [])},
            "lots": {l["id"]: l["now"] for l in (p.get("lots") or [])},
        }
        msgs: list[str] = []
        gate = int(self._cfg("coin_gate", 500) or 500)
        pb = prev.get("bids") or {}
        for bid, b in cur["bids"].items():
            old = pb.get(bid) or {}
            if old.get("lead") and not b["lead"]:
                msgs.append(f"{bid} 被人顶到 {b['now']:,}，我们落后了（封顶 {b['cap']:,}）")
            elif b["cap"] and b["now"] >= b["cap"] and old.get("now", 0) < b["now"]:
                msgs.append(f"{bid} 顶到我们的封顶 {b['cap']:,} 了，下一口就出局")
            elif old.get("now") and b["now"] - old["now"] >= max(150, int(old["now"] * 0.05)):
                msgs.append(f"{bid} 又抬了 {b['now'] - old['now']:,}，现价 {b['now']:,}")
        pc = prev.get("coin")
        if pc is not None and abs(cur["coin"] - pc) >= gate:
            d = cur["coin"] - pc
            msgs.append(f"鲸币{'多了' if d > 0 else '少了'} {abs(d):,}，现在 {cur['coin']:,}")
        st["snap"] = cur
        return msgs[:4]
