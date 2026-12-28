import json
import math
import re
import time
from datetime import datetime as dt

from flask import Blueprint, request, session, jsonify
from db import *
from ext import *

app = Blueprint("analytics", "analytics")

POSITIVE_REACTIONS = {
    "👍", "❤️", "♥️", "🔥", "🎉", "👏", "😍", "🤩", "💯", "😂", "✨", "🙌", "🥳", "💖", "😊", "👌",
}
NEGATIVE_REACTIONS = {
    "👎", "💩", "😡", "🤬", "🤮", "😢", "💔", "😒", "🙄", "😭", "😤",
}

TOPIC_KEYWORDS = {
    "tech": ("код", "python", "питон", "js", "javascript", "rust", "сервер", "бот", "api", "програм", "приложен", "сайт", "обновлен", "linux", "ai", "ии", "нейросет", "code", "dev", "app", "bot"),
    "gaming": ("игр", "doom", "дум", "minecraft", "майнкрафт", "steam", "fps", "3d", "3д", "гейм", "киберспорт", "шутер", "rpg", "game", "play"),
    "music": ("музык", "трек", "песн", "альбом", "концерт", "гитар", "рэп", "рок", "бит", "music", "song", "track"),
    "art": ("арт", "рисун", "дизайн", "фото", "картин", "анимац", "эмодзи", "стиль", "art", "design", "draw"),
    "memes": ("мем", "шутк", "прикол", "анекдот", "смешн", "лол", "кек", "ржу", "юмор", "meme", "joke", "lol"),
    "news": ("новост", "событ", "анонс", "релиз", "вышло", "выход", "объявлен", "news", "update", "release"),
    "science": ("наук", "космос", "физик", "математ", "химия", "биолог", "исследован", "учён", "планет", "science", "space"),
    "movies": ("кино", "фильм", "сериал", "аниме", "трейлер", "актёр", "сюжет", "movie", "film", "anime"),
    "sport": ("спорт", "футбол", "баскетбол", "зал", "трениров", "бег", "матч", "sport", "gym"),
    "food": ("еда", "рецепт", "готов", "пицц", "кофе", "чай", "вкусн", "кухн", "food", "coffee"),
    "lifestyle": ("жизн", "день", "утро", "вечер", "настроен", "мысл", "совет", "истор", "путешеств", "книг"),
    "community": ("пикник", "лавочк", "clody", "клоди", "чат", "друз", "общен", "опрос", "конкурс"),
}

CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")
UKRAINIAN_RE = re.compile(r"[іїєґІЇЄҐ]")
LATIN_RE = re.compile(r"[a-zA-Z]")
SPANISH_RE = re.compile(r"[áéíóúñ¿¡ÁÉÍÓÚÑ]")
WORD_RE = re.compile(r"[a-zA-Zа-яА-ЯёЁ0-9_]{2,}")


def today_key(ts=None):
    t = dt.fromtimestamp(ts if ts is not None else time.time())
    return f"{t.year:04d} {t.month:02d} {t.day:02d}"


def parse_day_key(key):
    parts = str(key).strip().split()
    if len(parts) != 3:
        raise ValueError("Invalid date format, expected 'YYYY MM DD'")
    return dt(year=int(parts[0]), month=int(parts[1]), day=int(parts[2]))


def _safe_json(raw):
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def detect_language(text):
    if not text:
        return "ru"
    if UKRAINIAN_RE.search(text):
        return "uk"
    cyr = len(CYRILLIC_RE.findall(text))
    lat = len(LATIN_RE.findall(text))
    if cyr >= lat and cyr > 0:
        return "ru"
    if lat > 0:
        if SPANISH_RE.search(text):
            return "es"
        return "en"
    return "ru"


def detect_topics(text):
    low = (text or "").lower()
    if not low.strip():
        return ["general"]
    scores = []
    for topic, kws in TOPIC_KEYWORDS.items():
        hits = sum(1 for kw in kws if kw in low)
        if hits > 0:
            scores.append((hits, topic))
    if not scores:
        return ["general"]
    scores.sort(reverse=True)
    return [t for _, t in scores[:3]]


def estimate_reading_seconds(content, cdn=None):
    words = len(WORD_RE.findall(content or ""))
    media_cnt = len(cdn or [])
    # Average comfortable reading speed ~3.3 words/sec + 2.5s per media attachment
    return round(max(3.0, min(90.0, words / 3.3 + media_cnt * 2.5)), 2)


def ensure_post_meta(post, picnic_name="", picnic_desc=""):
    pdata = _safe_json(post.data)
    meta = pdata.get("meta")
    if isinstance(meta, dict) and meta.get("lang") and meta.get("topics") and meta.get("expected_read_sec"):
        return meta
    combined = " ".join(x for x in [post.content or "", picnic_name or "", picnic_desc or ""] if x).strip()
    meta = {
        "lang": detect_language(combined),
        "topics": detect_topics(combined),
        "expected_read_sec": estimate_reading_seconds(post.content, post.cdn),
    }
    pdata["meta"] = meta
    post.data = json.dumps(pdata, ensure_ascii=False)
    return meta


def empty_analytics():
    return {
        "views": {},
        "average_seconds_for_reading": {},
        "shows": {},
        "real_views": {},
        "ctr": {},
        "subscribed": {},
        "skipped": {},
        "%likes": {},
        "%potentiality": {},
    }


def _last_cumulative(series, day_k):
    if day_k in series:
        return series[day_k]
    if not series:
        return 0
    # Latest date <= day_k
    prev_keys = sorted(k for k in series.keys() if k <= day_k)
    if prev_keys:
        return series[prev_keys[-1]]
    return 0


def compute_potentiality(views, shows, real_views, avg_read_sec, expected_read_sec, subscribed, ctr, likes_pct):
    """Computes %potentiality in [0.0, 1.0] following the exact graph:
    Prosmotry -> CTR -> Subscribed -> %potentiality
    Prosmotry -> Reading sec -> Real views -> %likes -> %potentiality
    Prosmotry + Reading sec + Real views -> Skipped -> (Real views / Views) -> %potentiality
    """
    expected = max(3.0, float(expected_read_sec or 4.0))
    ratio_rv_v = min(1.0, real_views / max(1.0, float(views)))
    read_score = min(1.0, float(avg_read_sec) / expected)
    real_show_rate = min(1.0, real_views / max(1.0, float(shows)))
    sub_score = min(1.0, (subscribed / max(1.0, float(views))) * 8.0)
    ctr_score = min(1.0, float(ctr) * 3.0)
    likes_score = max(0.0, min(1.0, float(likes_pct)))

    observed = (
        0.28 * ratio_rv_v
        + 0.22 * read_score
        + 0.20 * likes_score
        + 0.14 * real_show_rate
        + 0.10 * sub_score
        + 0.06 * ctr_score
    )

    # Bayesian exploration prior: new posts start with high potentiality (0.76)
    # so the algorithm tests them widely; as `shows` grows, real data dominates.
    prior_strength = 12.0
    prior_val = 0.76
    blended = (prior_val * prior_strength + observed * max(0.0, float(shows))) / (prior_strength + max(0.0, float(shows)))
    return round(max(0.0, min(1.0, blended)), 4)


def _ensure_day(analytics, meta_a, day_k):
    for k in ("views", "shows", "real_views", "subscribed", "skipped"):
        if k not in analytics or not isinstance(analytics[k], dict):
            analytics[k] = {}
        if day_k not in analytics[k]:
            analytics[k][day_k] = int(_last_cumulative(analytics[k], day_k) or 0)

    for k in ("average_seconds_for_reading", "ctr", "%likes", "%potentiality"):
        if k not in analytics or not isinstance(analytics[k], dict):
            analytics[k] = {}

    day_m = meta_a.setdefault("days", {}).setdefault(day_k, {
        "read_sum": 0.0,
        "read_cnt": 0,
        "clicks": 0,
        "views_today": 0,
        "shows_today": 0,
        "pos_today": 0,
        "neg_today": 0,
    })
    return day_m


def _recompute_day_derived(analytics, day_m, day_k, expected_read_sec):
    shows = int(analytics["shows"].get(day_k, 0))
    views = int(analytics["views"].get(day_k, 0))
    real_views = int(analytics["real_views"].get(day_k, 0))
    subscribed = int(analytics["subscribed"].get(day_k, 0))

    # skipped is cumulative: shows - real_views (never negative)
    analytics["skipped"][day_k] = max(0, shows - real_views)

    # Daily average reading seconds
    if day_m["read_cnt"] > 0:
        avg_sec = round(day_m["read_sum"] / day_m["read_cnt"], 1)
    else:
        avg_sec = float(analytics["average_seconds_for_reading"].get(day_k, 0))
    analytics["average_seconds_for_reading"][day_k] = avg_sec

    # Daily CTR (picnic clicks today / views or shows today)
    denom_ctr = max(1, day_m["views_today"], day_m["shows_today"])
    ctr = round(min(1.0, day_m["clicks"] / denom_ctr), 4)
    analytics["ctr"][day_k] = ctr

    # Daily %likes (positive / (positive + negative))
    pos = day_m["pos_today"]
    neg = day_m["neg_today"]
    if pos + neg > 0:
        likes_pct = round(pos / (pos + neg), 4)
    else:
        likes_pct = float(analytics["%likes"].get(day_k, 1.0))
    analytics["%likes"][day_k] = likes_pct

    # Daily %potentiality
    pot = compute_potentiality(
        views=views,
        shows=shows,
        real_views=real_views,
        avg_read_sec=avg_sec,
        expected_read_sec=expected_read_sec,
        subscribed=subscribed,
        ctr=ctr,
        likes_pct=likes_pct,
    )
    analytics["%potentiality"][day_k] = pot
    return pot


def record_post_event(post, event_type, seconds=0.0, like_delta=0, commit=True):
    """Mutates post.data['analytics'] cleanly and commits."""
    if post is None:
        return None
    pdata = _safe_json(post.data)
    analytics = pdata.get("analytics")
    if not isinstance(analytics, dict):
        analytics = empty_analytics()
    meta_a = pdata.get("_analytics_meta")
    if not isinstance(meta_a, dict):
        meta_a = {"days": {}}

    post_meta = pdata.get("meta")
    if not isinstance(post_meta, dict) or not post_meta.get("expected_read_sec"):
        post_meta = {
            "lang": detect_language(post.content or ""),
            "topics": detect_topics(post.content or ""),
            "expected_read_sec": estimate_reading_seconds(post.content, post.cdn),
        }
        pdata["meta"] = post_meta

    expected_sec = float(post_meta.get("expected_read_sec") or 4.0)
    day_k = today_key()
    day_m = _ensure_day(analytics, meta_a, day_k)

    if event_type == "show":
        analytics["shows"][day_k] += 1
        day_m["shows_today"] += 1
    elif event_type == "view":
        sec = max(0.5, min(120.0, float(seconds or 0.0)))
        analytics["views"][day_k] += 1
        day_m["views_today"] += 1
        # Ensure shows >= views
        if analytics["shows"][day_k] < analytics["views"][day_k]:
            analytics["shows"][day_k] = analytics["views"][day_k]
            day_m["shows_today"] = max(day_m["shows_today"], day_m["views_today"])
        day_m["read_sum"] += sec
        day_m["read_cnt"] += 1
        # Real (engaged) view: read > half of expected reading time
        if sec >= expected_sec * 0.5:
            analytics["real_views"][day_k] += 1
    elif event_type == "click_picnic":
        day_m["clicks"] += 1
    elif event_type == "subscribe":
        analytics["subscribed"][day_k] += 1
    elif event_type == "like":
        if like_delta > 0:
            day_m["pos_today"] += 1
        elif like_delta < 0:
            day_m["neg_today"] += 1

    _recompute_day_derived(analytics, day_m, day_k, expected_sec)

    # Prune _analytics_meta days older than 45 days so JSON stays compact
    if len(meta_a.get("days", {})) > 45:
        for old_k in sorted(meta_a["days"].keys())[:-45]:
            meta_a["days"].pop(old_k, None)

    pdata["analytics"] = analytics
    pdata["_analytics_meta"] = meta_a
    post.data = json.dumps(pdata, ensure_ascii=False)
    if commit:
        db.session.commit()
    return analytics


def get_post_potentiality(post):
    """Fast O(1) potentiality & shows reader for the feed recommendation engine."""
    pdata = _safe_json(post.data)
    analytics = pdata.get("analytics")
    if not isinstance(analytics, dict):
        # Fresh post with no shows yet -> high initial exploration potentiality
        return 0.78, 0
    shows_map = analytics.get("shows") or {}
    pot_map = analytics.get("%potentiality") or {}
    shows = 0
    if shows_map:
        latest_s = max(shows_map.keys())
        shows = int(shows_map.get(latest_s) or 0)
    if pot_map:
        latest_p = max(pot_map.keys())
        return float(pot_map.get(latest_p, 0.78)), shows
    return 0.78, shows


@app.route("/api/analytics/event", methods=["POST"])
def track_analytics_event():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    body = request.get_json(silent=True) or {}
    post_id = body.get("post_id")
    event_type = body.get("type")
    seconds = body.get("seconds", 0)
    if post_id is None or event_type not in ("show", "view", "click_picnic", "subscribe"):
        return jsonify("Bad Request"), 400

    pmessage = PMessage.query.filter_by(id=int(post_id)).first()
    if pmessage is None:
        return jsonify("Not Found"), 404

    # Also mark post as read when a genuine view occurs
    if event_type == "view":
        read_list = list(pmessage.read or [])
        if uid not in read_list:
            read_list.append(uid)
            pmessage.read = read_list

    record_post_event(pmessage, event_type, seconds=seconds, commit=True)
    return jsonify("Success"), 200


@app.route("/api/analytics/pmessage", methods=["POST"])
def get_analytics_pmessage():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    body = request.get_json(silent=True) or {}
    post_id = body.get("id")
    period = body.get("period", 0)
    if post_id is None or period is None:
        return jsonify("Bad Request"), 400

    p1_ts = None
    p2_ts = None
    if period == 0:
        pass
    elif isinstance(period, list) and len(period) == 2:
        try:
            d1 = parse_day_key(period[0])
            d2 = parse_day_key(period[1])
            p1_ts = d1.timestamp()
            p2_ts = d2.timestamp()
            if p1_ts > p2_ts:
                p1_ts, p2_ts = p2_ts, p1_ts
        except Exception:
            return jsonify("Not Acceptable"), 406
    else:
        return jsonify("Not Acceptable"), 406

    pmessage = PMessage.query.filter_by(id=int(post_id)).first()
    if pmessage is None:
        return jsonify("Not Found"), 404

    picnic = Picnic.query.filter_by(id=pmessage.picnic).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    if uid not in (picnic.admins or []):
        return jsonify("You aren't admin"), 403

    pdata = _safe_json(pmessage.data)
    raw_analytics = pdata.get("analytics")
    if not isinstance(raw_analytics, dict):
        raw_analytics = empty_analytics()

    base_keys = (
        "views",
        "average_seconds_for_reading",
        "shows",
        "real_views",
        "ctr",
        "subscribed",
        "skipped",
        "%likes",
        "%potentiality",
    )

    # Always compute today's snapshot regardless of selected period (for 3D pyramid & potentiality graph)
    day_k = today_key()
    today_snap = {
        "date": day_k,
        "views": int(_last_cumulative(raw_analytics.get("views") or {}, day_k) or 0),
        "shows": int(_last_cumulative(raw_analytics.get("shows") or {}, day_k) or 0),
        "real_views": int(_last_cumulative(raw_analytics.get("real_views") or {}, day_k) or 0),
        "subscribed": int(_last_cumulative(raw_analytics.get("subscribed") or {}, day_k) or 0),
        "skipped": int(_last_cumulative(raw_analytics.get("skipped") or {}, day_k) or 0),
        "average_seconds_for_reading": float((raw_analytics.get("average_seconds_for_reading") or {}).get(day_k, 0) or 0),
        "ctr": float((raw_analytics.get("ctr") or {}).get(day_k, 0) or 0),
        "%likes": float((raw_analytics.get("%likes") or {}).get(day_k, 1.0) if day_k in (raw_analytics.get("%likes") or {}) else 1.0),
        "%potentiality": float((raw_analytics.get("%potentiality") or {}).get(day_k, get_post_potentiality(pmessage)[0])),
    }
    today_snap["real_to_views_ratio"] = round(
        today_snap["real_views"] / max(1, today_snap["views"]), 4
    )

    result = {}
    for col in base_keys:
        series = raw_analytics.get(col)
        if not isinstance(series, dict):
            result[col] = {}
            continue
        if period == 0:
            result[col] = dict(sorted(series.items()))
        else:
            filtered = {}
            for dk, val in sorted(series.items()):
                try:
                    t = parse_day_key(dk).timestamp()
                except Exception:
                    continue
                if p1_ts <= t <= p2_ts:
                    filtered[dk] = val
            result[col] = filtered

    result["_today"] = today_snap
    result["_meta"] = pdata.get("meta") or {
        "lang": detect_language(pmessage.content or ""),
        "topics": detect_topics(pmessage.content or ""),
        "expected_read_sec": estimate_reading_seconds(pmessage.content, pmessage.cdn),
    }
    return jsonify(result), 200
