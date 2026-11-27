"""The Today page: the latest value of everything, trends against your own baseline, and plain-language insights."""
from __future__ import annotations

import datetime as _dt
import json
import statistics as st

from . import hevy
from .store import TZ, day_summary, _local_day

MUSCLE_GROUPS = {"chest": "chest", "lats": "back", "upper_back": "back", "lower_back": "back", "traps": "back",
                 "quadriceps": "legs", "hamstrings": "legs", "glutes": "legs", "calves": "legs", "adductors": "legs",
                 "abductors": "legs", "shoulders": "shoulders", "biceps": "arms", "triceps": "arms", "forearms": "arms",
                 "abdominals": "core"}


def _med(vals):
    vals = [v for v in vals if v is not None]
    return st.median(vals) if vals else None


def build(store) -> dict:
    db = store.db
    today = _dt.datetime.now(TZ).date()
    days = [day_summary(db, (today - _dt.timedelta(days=i)).isoformat()) for i in range(29, -1, -1)]
    cur = days[-1]

    def latest(key, getter=None):
        g = getter or (lambda d: d.get(key))
        for d in reversed(days):
            v = g(d)
            if v is not None:
                return v, d["day"]
        return None, None

    def series(getter, n=14):
        return [{"day": d["day"], "v": getter(d)} for d in days[-n:]]

    sleep_v, sleep_day = latest("sleep")
    hrv_v, hrv_day = latest("hrv_status", lambda d: (d.get("hrv_status") or {}).get("last_night_average") and d["hrv_status"])
    rhr_v, rhr_day = latest("rhr")
    bb_v, bb_day = latest("bb_last")
    stress_v, stress_day = latest("stress_avg")
    steps_v, steps_day = latest("steps")
    need_v, _ = latest("sleep_need")

    T = store.training()
    acts = store.list_activities(400)
    now = _dt.datetime.now(TZ).timestamp()
    last = next((a for a in acts if a.get("start")), None)
    week_start = _dt.datetime.combine(today - _dt.timedelta(days=today.weekday()), _dt.time(), TZ).timestamp()
    this_week = [a for a in acts if (a.get("start") or 0) >= week_start]
    # average sessions per week over the 8 full weeks before this one
    prev = [a for a in acts if week_start - 56 * 86400 <= (a.get("start") or 0) < week_start]
    avg_week = len(prev) / 8
    act_days = sorted({_local_day(a["start"]) for a in acts if a.get("start")}, reverse=True)
    streak = 0
    d = today if today in act_days else today - _dt.timedelta(days=1)
    while d in act_days:
        streak += 1
        d -= _dt.timedelta(days=1)

    S = hevy.strength_overview(store, TZ) if store.settings().get("hevy_api_key") else None

    cards = {
        "sleep": sleep_v and {"day": sleep_day, "score": sleep_v.get("score"), "asleep": sleep_v.get("asleep"),
                              "stages": sleep_v.get("stages"), "need": need_v,
                              "trend": series(lambda d: (d.get("sleep") or {}).get("score"))},
        "body_battery": bb_v is not None and {"day": bb_day, "value": bb_v,
                                              "estimate": "bb" in next((d.get("estimated") or [] for d in days if d["day"] == bb_day), []),
                                              "high": next((d.get("bb_high") for d in days if d["day"] == bb_day), None),
                                              "low": next((d.get("bb_low") for d in days if d["day"] == bb_day), None),
                                              "trend": series(lambda d: d.get("bb_high"))},
        "hrv": hrv_v and {"day": hrv_day, "value": hrv_v.get("last_night_average"), "weekly": hrv_v.get("weekly_average"),
                          "low": hrv_v.get("baseline_balanced_lower"), "high": hrv_v.get("baseline_balanced_upper"),
                          "status": hrv_v.get("status"),
                          "trend": series(lambda d: (d.get("hrv_status") or {}).get("last_night_average"))},
        "rhr": rhr_v and {"day": rhr_day, "value": rhr_v, "baseline": _med([d.get("rhr") for d in days[:-1]]),
                          "trend": series(lambda d: d.get("rhr"))},
        "stress": stress_v is not None and {"day": stress_day, "value": stress_v,
                                            "estimate": "stress" in next((d.get("estimated") or [] for d in days if d["day"] == stress_day), []),
                                            "time": next((d.get("stress_time") for d in days if d["day"] == stress_day), None),
                                            "trend": series(lambda d: d.get("stress_avg"))},
        "steps": steps_v is not None and {"day": steps_day, "value": steps_v, "goal": int(store.settings().get("steps_goal") or 8000),
                                          "trend": series(lambda d: d.get("steps"), 7)},
        "week": {"sessions": len(this_week), "avg": round(avg_week, 1), "streak": streak,
                 "intensity": (T.get("weeks") or [{}])[-1].get("intensity", 0),
                 "distance": sum(a.get("distance") or 0 for a in this_week),
                 "time": sum(a.get("timer_time") or 0 for a in this_week),
                 "days": [(today - _dt.timedelta(days=today.weekday() - i)).isoformat() in
                          {_local_day(a["start"]).isoformat() for a in this_week} for i in range(7)]},
        "last": last and {k: last.get(k) for k in ("id", "title", "sport", "sub_sport", "start", "distance", "timer_time",
                                                   "avg_hr", "strength", "load", "tz_offset", "total_calories")},
    }
    # every training day of the last 13 weeks (Monday-aligned), for the consistency map
    start = today - _dt.timedelta(days=today.weekday() + 7 * 12)
    trained = sorted({d.isoformat() for d in act_days if d >= start})
    weeks_hit = 0
    for w in range(13):
        a_ = start + _dt.timedelta(days=7 * w)
        n = sum(1 for d in act_days if a_ <= d < a_ + _dt.timedelta(days=7))
        weeks_hit += n >= max(1, round(avg_week)) if w < 12 else 0
    cards["consistency"] = {"start": start.isoformat(), "days": trained, "weeks_hit": weeks_hit, "weeks": 12,
                            "target": max(1, round(avg_week))}
    y = days[-2]
    cards["food"] = cur.get("food") and {"day": cur["day"], **cur["food"], "burned": cur.get("calories")}
    w_v, w_day = latest("weight")
    if w_v is not None:
        ws = [(d["day"], d.get("weight")) for d in days if d.get("weight") is not None]
        cards["weight"] = {"day": w_day, "value": w_v, "body_fat": next((d.get("body_fat") for d in reversed(days) if d.get("body_fat")), None),
                           "change": round(w_v - ws[0][1], 1) if len(ws) > 1 else None, "since": ws[0][0] if len(ws) > 1 else None,
                           "trend": series(lambda d: d.get("weight"), 30)}
    cal_v, cal_day = latest("calories")
    if cal_v:
        cards["calories"] = {"day": cal_day, **cal_v, "trend": series(lambda d: (d.get("calories") or {}).get("total"), 7)}
    return {"day": today.isoformat(), "cards": cards, "readiness": T.get("readiness"), "recovery": T.get("recovery"),
            "status": T.get("status"), "load": T.get("load"), "vo2max": T.get("vo2max"), "focus": T.get("focus"),
            "insights": insights(cards, T, S, today, days), "morning": morning(cards, T, S, today, days),
            "mm_connected": bool(store.settings().get("mm_token") or store.settings().get("hc_last")), "available": available(db), **status(db)}


def status(db) -> dict:
    """When new data last arrived (a new file in the inbox) and how fresh the newest measurement is."""
    r = db.execute("SELECT MAX(ts) FROM (SELECT MAX(ts) ts FROM sample UNION ALL SELECT MAX(start) FROM activity)").fetchone()
    imp = db.execute("SELECT MAX(seen) FROM seen_file").fetchone()
    ch = db.execute("SELECT v FROM setting WHERE k='changed'").fetchone()
    return {"synced": r[0] if r else None, "imported": imp[0] if imp else None,
            "changed": json.loads(ch[0]) if ch else None}


def morning(c, T, S, today, days) -> dict | None:
    """Morning report: how you slept, how recovered you are, and what that means for today."""
    sl = c.get("sleep")
    if not sl or sl.get("day") != today.isoformat():
        return None
    cur = days[-1]
    full = cur.get("sleep") or {}
    lines = []
    need = sl.get("need") or 8 * 3600
    if sl.get("asleep"):
        diff = sl["asleep"] - need
        lines.append({"k": "sleep", "label": "Sleep", "value": sl["asleep"], "fmt": "dur",
                      "note": "enough" if diff >= -15 * 60 else f"{-diff / 3600:.1f} h short", "tone": "good" if diff >= -15 * 60 else "warn"})
    h = c.get("hrv")
    if h and h.get("day") == today.isoformat() and h.get("value"):
        tone = "warn" if h.get("low") and h["value"] < h["low"] else "good" if h.get("low") else "neutral"
        lines.append({"k": "hrv", "label": "HRV", "value": round(h["value"]), "unit": "ms",
                      "note": "below your range" if tone == "warn" else "in your range" if tone == "good" else "building baseline", "tone": tone})
    r = c.get("rhr")
    if r and r.get("day") == today.isoformat() and r.get("baseline"):
        d = r["value"] - r["baseline"]
        lines.append({"k": "rhr", "label": "Resting HR", "value": r["value"], "unit": "bpm",
                      "note": "your normal" if abs(d) < 2 else f"{d:+.0f} vs normal", "tone": "warn" if d >= 4 else "good" if d <= 0 else "neutral"})
    bb_end = full.get("bb_end")
    if bb_end is not None:
        lines.append({"k": "bb", "label": "Energy", "value": round(bb_end), "unit": "",
                      "note": "at wake-up", "tone": "good" if bb_end >= 60 else "warn" if bb_end < 35 else "neutral"})

    R, rec = T.get("readiness") or {}, T.get("recovery") or {}
    score, left = R.get("score"), rec.get("hours_left") or 0
    if left > 24 or (score is not None and score < 25):
        plan, word = "Rest or a walk. Your body is still recovering.", "Rest"
    elif left > 6 or (score is not None and score < 50):
        plan, word = "Easy day: zone 2 cardio, mobility or light technique work.", "Easy"
    elif score is not None and score < 75:
        plan, word = "A normal training day. Keep the hard efforts short.", "Normal"
    else:
        plan, word = "You are well recovered: a good day for a hard session or heavy lifts.", "Go"

    # what to train: the main muscle group you have rested longest (from Hevy)
    suggest = None
    if S and word != "Rest":
        last = {}
        for w in S.get("recent") or []:
            for m, n in (w.get("muscles") or {}).items():
                g = MUSCLE_GROUPS.get(m)
                if g and n >= 1 and w.get("start"):
                    last[g] = max(last.get(g, 0), w["start"])
        now = _dt.datetime.now(TZ).timestamp()
        cands = [(g, (now - last[g]) / 86400 if g in last else 99) for g in ("legs", "back", "chest", "shoulders")]
        g, idle = max(cands, key=lambda x: x[1])
        if idle >= 3:
            suggest = f"{g.capitalize()} {'are' if g in ('legs', 'shoulders') else 'is'} the most rested: last trained {'over 4 weeks' if idle >= 28 else f'{idle:.0f} days'} ago."

    yday = days[-2]
    yesterday = {"steps": yday.get("steps"), "calories": (yday.get("calories") or {}).get("total"),
                 "food": (yday.get("food") or {}).get("kcal"), "intensity": (yday.get("intensity") or {}).get("total")}
    return {"score": sl.get("score"), "lines": lines, "plan": plan, "word": word, "readiness": score,
            "level": R.get("level"), "suggest": suggest, "yesterday": {k: v for k, v in yesterday.items() if v}}



def insights(c, T, S, today, days) -> list[dict]:
    """Short observations, always against your own numbers rather than population averages."""
    out = []

    def add(kind, text, tone="neutral", link=None):
        out.append({"kind": kind, "text": text, "tone": tone, "link": link})

    fresh = lambda card: card and card.get("day") and (today - _dt.date.fromisoformat(card["day"])).days <= 1

    r = c.get("rhr")
    if fresh(r) and r.get("baseline"):
        diff = r["value"] - r["baseline"]
        if diff >= 4:
            add("rhr", f"Resting heart rate is {diff:.0f} bpm above your normal ({r['baseline']:.0f}). "
                       "That often means stress, too little sleep or an illness coming on: go easy today.", "warn", "/health")
        elif diff <= -3:
            add("rhr", f"Resting heart rate is {-diff:.0f} bpm below your normal: a sign you are well recovered.", "good", "/health")

    h = c.get("hrv")
    if fresh(h) and h.get("value") and h.get("low"):
        if h["value"] < h["low"]:
            add("hrv", f"HRV last night ({h['value']:.0f} ms) was below your balanced range "
                       f"({h['low']:.0f}–{h['high']:.0f} ms). Your body is still working on something.", "warn", "/health")
        elif h.get("high") and h["value"] > h["high"]:
            add("hrv", f"HRV last night ({h['value']:.0f} ms) was above your usual range.", "neutral", "/health")

    # sleep debt over the last 7 nights
    need = (c.get("sleep") or {}).get("need") or 8 * 3600
    nights = [(d.get("sleep") or {}).get("asleep") for d in days[-7:]]
    nights = [n for n in nights if n]
    if len(nights) >= 3:
        debt = sum(need - n for n in nights)
        if debt > 3 * 3600:
            add("sleep", f"You slept {debt / 3600:.1f} h less than you need over the last {len(nights)} nights. "
                         "An earlier night pays it back faster than a lie-in.", "warn", "/health")
        elif debt < 0:
            add("sleep", f"You got all the sleep you need over the last {len(nights)} nights.", "good", "/health")

    w = c["week"]
    if w["streak"] >= 4:
        add("streak", f"{w['streak']} days in a row with training. Plan a rest day soon: that is when you get stronger.", "neutral")
    elif w["avg"] >= 1 and w["sessions"] >= round(w["avg"]) and today.weekday() < 6:
        add("week", f"{w['sessions']} sessions this week: you already matched your usual {w['avg']:.1f} a week.", "good", "/calendar")

    last = c.get("last")
    if last and last.get("start"):
        idle = (_dt.datetime.now(TZ).timestamp() - last["start"]) / 86400
        if idle >= 4:
            add("idle", f"No training for {idle:.0f} days. Even a short easy session keeps your fitness from slipping.", "warn")

    fb = (T.get("focus") or {}).get("feedback") or ""
    if "anaerobic shortage" in fb.lower():
        add("focus", "Load focus: you do almost no anaerobic work. Short, hard intervals (like 6 × 30 s) would fill that gap.", "neutral", "/training")
    elif "high aerobic shortage" in fb.lower():
        add("focus", "Load focus: almost all your cardio is easy. One tempo or interval run a week would raise your VO2 max faster.", "neutral", "/training")
    elif "low aerobic shortage" in fb.lower():
        add("focus", "Load focus: you need more easy, long sessions. They build the base the hard ones stand on.", "neutral", "/training")

    if S:
        groups = {}
        for m, n in (S.get("muscles_28") or {}).items():
            g = MUSCLE_GROUPS.get(m)
            if g:
                groups[g] = groups.get(g, 0) + n
        missing = [g for g in ("legs", "back", "chest", "shoulders") if groups.get(g, 0) < 3]
        if S.get("recent") and missing:
            add("muscles", f"Your last 4 weeks of strength training had almost no {' or '.join(missing)} work. "
                           "A balanced program protects your joints and posture.", "neutral", "/strength")
        prs = []
        for e in S.get("exercises", []):
            hist = e.get("history") or []
            if len(hist) >= 2 and hist[-1]["t"] >= _dt.datetime.now(TZ).timestamp() - 7 * 86400:
                best_before = max((x.get("e1rm") or 0) for x in hist[:-1])
                if hist[-1].get("e1rm") and hist[-1]["e1rm"] > best_before > 0:
                    prs.append(e["title"])
        if prs:
            add("pr", f"New est. 1RM this week: {', '.join(prs[:3])}{' and more' if len(prs) > 3 else ''}. Nice work.", "good",
                f"/strength/exercise/{prs[0]}")

    order = {"warn": 0, "good": 1, "neutral": 2}
    return sorted(out, key=lambda i: order[i["tone"]])[:6]


def available(db) -> list[str]:
    """What this watch has ever sent: tiles for anything else are hidden instead of showing an empty '–'."""
    out = [k for k in ("hr", "stress", "bb", "hrv", "spo2", "resp", "sleep")
           if db.execute("SELECT 1 FROM sample WHERE kind IN (?, ?) LIMIT 1", (k, k + "_est")).fetchone()]
    if db.execute("SELECT 1 FROM steps LIMIT 1").fetchone():
        out.append("steps")
    if db.execute("SELECT 1 FROM cal LIMIT 1").fetchone():
        out.append("cal")
    if db.execute("SELECT 1 FROM health_rec WHERE kind='rhr' LIMIT 1").fetchone():
        out.append("rhr")
    if db.execute("SELECT 1 FROM activity WHERE sport IN ('running','walking','hiking') LIMIT 1").fetchone():
        out.append("runs")
    return out
