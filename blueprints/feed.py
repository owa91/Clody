from flask import Blueprint, request, session, jsonify
from ext import *
from db import *
from blueprints.analytics import (
    POSITIVE_REACTIONS,
    NEGATIVE_REACTIONS,
    ensure_post_meta,
    get_post_potentiality,
    record_post_event,
)
import json
import math
import time
from collections import defaultdict

app = Blueprint("feed", "feed")

MAX_POSTS_PER_REQUEST = 25
MIN_SHOWS_FOR_CUTOFF = 20
LOW_POTENTIALITY_CUTOFF = 0.22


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


def _freshness_score(created_at, now_ts):
    if not created_at:
        return 0.35
    age_hours = max(0.0, (now_ts - float(created_at)) / 3600.0)
    fast = math.exp(-age_hours / 36.0)
    slow = math.exp(-age_hours / 720.0)
    return 0.25 + 0.45 * fast + 0.30 * slow


@app.route("/api/feed/get_posts")
def get_posts():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()
    if user is None:
        return jsonify("Not Authorized"), 400
    data = load_data(user)

    raw_exclude = request.args.get("exclude", "")
    client_excluded = {int(x) for x in raw_exclude.split(",") if x.strip().isdigit()}

    friends = set(data.get("friends") or [])
    enemies = set(data.get("enemies") or [])
    is_adult = bool(data.get("is_adult"))
    show_sensitive = bool((data.get("settings") or {}).get("show_sensitive_in_feed"))

    # Explicit feed reactions (likes/dislikes)
    reactions_list = data.get("posts_reactions") or []
    explicit_weights = {}
    disliked_post_ids = set()
    if isinstance(reactions_list, list):
        for r in reactions_list:
            if isinstance(r, dict) and "id" in r and "w" in r:
                pid = int(r["id"])
                w = float(r["w"])
                explicit_weights[pid] = w
                if w < 0:
                    disliked_post_ids.add(pid)

    # Load picnics metadata
    all_picnics = Picnic.query.all()
    picnic_info = {}
    joined_picnics = set()
    banned_picnics = set()
    friends_picnic_counts = defaultdict(int)

    for p in all_picnics:
        pdata = _safe_json(p.data)
        members = set(p.members or [])
        bans = set(p.bans or [])
        if uid in members:
            joined_picnics.add(p.id)
        if uid in bans:
            banned_picnics.add(p.id)
        if friends:
            overlap = len(members & friends)
            if overlap:
                friends_picnic_counts[p.id] = overlap
        picnic_info[p.id] = {
            "name": p.name or "",
            "description": pdata.get("description") or "",
            "original": bool(pdata.get("original")),
            "is_adult": bool(pdata.get("is_adult")),
            "member_count": max(1, len(members)),
        }

    all_posts = PMessage.query.all()
    if not all_posts:
        return jsonify([]), 200

    post_by_id = {p.id: p for p in all_posts}

    # Ensure every post has cached lang + topics + expected_read_sec (fast O(1) once cached)
    meta_dirty = False
    post_meta_map = {}
    for p in all_posts:
        pdata = _safe_json(p.data)
        if not isinstance(pdata.get("meta"), dict) or not pdata["meta"].get("lang") or not pdata["meta"].get("topics"):
            pinfo = picnic_info.get(p.picnic, {})
            post_meta_map[p.id] = ensure_post_meta(p, pinfo.get("name", ""), pinfo.get("description", ""))
            meta_dirty = True
        else:
            post_meta_map[p.id] = pdata["meta"]
    if meta_dirty:
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()

    # Build user's topic, language, and picnic preference profile from liked posts & positive reactions
    my_reactions = Reaction.query.filter_by(ispicnic=True, author=uid).all()
    liked_post_weights = {}
    for pid, w in explicit_weights.items():
        liked_post_weights[pid] = liked_post_weights.get(pid, 0.0) + w
    for r in my_reactions:
        if r.emoji in NEGATIVE_REACTIONS:
            liked_post_weights[r.message] = liked_post_weights.get(r.message, 0.0) - 1.2
            disliked_post_ids.add(r.message)
        elif r.emoji in POSITIVE_REACTIONS:
            liked_post_weights[r.message] = liked_post_weights.get(r.message, 0.0) + 1.5
        else:
            liked_post_weights[r.message] = liked_post_weights.get(r.message, 0.0) + 0.8

    topic_profile = defaultdict(float)
    lang_profile = defaultdict(float)
    picnic_affinity = defaultdict(float)

    for pid, w in liked_post_weights.items():
        post_obj = post_by_id.get(pid)
        if post_obj is None:
            continue
        meta = post_meta_map.get(pid, {})
        lang = meta.get("lang", "ru")
        topics = meta.get("topics") or ["general"]
        if w > 0:
            lang_profile[lang] += w
        for t in topics:
            topic_profile[t] += w
        picnic_affinity[post_obj.picnic] += w

    max_topic_pref = max((abs(v) for v in topic_profile.values()), default=1.0) or 1.0
    total_lang_pref = sum(lang_profile.values()) or 0.0

    # Score candidate posts purely on %potentiality + exploration + topic/lang match + freshness
    # Note: already-seen posts CAN be recommended again if their potentiality is strong
    # (only explicitly disliked posts or current-batch `exclude` are filtered out).
    now_ts = time.time()
    candidates = []

    for post in all_posts:
        if post.id in client_excluded or post.id in disliked_post_ids:
            continue
        if post.picnic in banned_picnics:
            continue
        if post.author in enemies:
            continue

        pinfo = picnic_info.get(post.picnic, {"member_count": 1, "original": False, "is_adult": False})
        if pinfo["is_adult"] and not (is_adult and show_sensitive):
            continue

        potentiality, shows = get_post_potentiality(post)

        # Core rule: once the algorithm has enough impressions (shows >= 20)
        # and is confident potentiality dropped below cutoff, STOP recommending it.
        if shows >= MIN_SHOWS_FOR_CUTOFF and potentiality < LOW_POTENTIALITY_CUTOFF:
            continue

        meta = post_meta_map.get(post.id, {"lang": "ru", "topics": ["general"]})
        post_lang = meta.get("lang", "ru")
        post_topics = meta.get("topics") or ["general"]

        # 1. Exploration boost for brand new posts (pushes new posts everywhere until enough shows)
        fresh = _freshness_score(post.created_at, now_ts)
        if shows < MIN_SHOWS_FOR_CUTOFF:
            exploration_boost = (1.0 - (shows / float(MIN_SHOWS_FOR_CUTOFF))) * 0.42 * (0.4 + 0.6 * fresh)
        else:
            exploration_boost = 0.0

        # 2. Topic match from user's liked posts [-0.5 .. 1.0]
        if topic_profile:
            raw_topic = sum(topic_profile.get(t, 0.0) for t in post_topics) / max(1, len(post_topics))
            s_topic = max(-0.5, min(1.0, raw_topic / max_topic_pref))
        else:
            s_topic = 0.15

        # 3. Language match [0.15 .. 1.0]
        if total_lang_pref > 0:
            lang_share = lang_profile.get(post_lang, 0.0) / total_lang_pref
            s_lang = 0.2 + 0.8 * lang_share
        else:
            s_lang = 1.0 if post_lang == "ru" else 0.7

        # 4. Picnic affinity & social signal
        s_picnic = math.tanh(picnic_affinity.get(post.picnic, 0.0) / 3.0) * 0.25
        if post.picnic in joined_picnics:
            s_picnic += 0.15
        if friends_picnic_counts.get(post.picnic, 0) > 0:
            s_picnic += min(0.18, 0.08 * friends_picnic_counts[post.picnic])

        # 5. Soft re-recommendation factor (allows showing good posts again, but prioritizes unseen)
        already_read = uid in (post.read or [])
        already_liked = explicit_weights.get(post.id, 0.0) > 0
        repeat_mult = 0.55 if already_liked else (0.72 if already_read else 1.0)

        # Priority weight for original picnics
        orig_mult = 1.32 if pinfo.get("original") else 1.0
        orig_bonus = 0.14 if pinfo.get("original") else 0.0

        # Master potentiality-driven score
        score = (
            0.48 * potentiality
            + 0.25 * s_topic
            + 0.08 * fresh
            + 0.19 * s_picnic
            + exploration_boost
            + orig_bonus
        ) * s_lang * repeat_mult * orig_mult

        age_hours = max(0.0, (now_ts - float(post.created_at)) / 3600.0) if post.created_at else 999.0
        is_older = age_hours >= 72.0

        jitter = ((hash((uid, post.id, int(now_ts // 900))) & 0xFFFF) / 65535.0) * 0.04
        candidates.append((score + jitter, post, potentiality, post.picnic not in joined_picnics, is_older))

    if not candidates:
        return jsonify([]), 200

    candidates.sort(key=lambda x: x[0], reverse=True)
    pool = candidates[: max(MAX_POSTS_PER_REQUEST * 5, 140)]

    # Ensure older quality posts stay represented in the candidate pool
    pool_ids = {item[1].id for item in pool}
    older_extras = [c for c in candidates[len(pool):] if c[4] and c[2] >= 0.35][:25]
    for item in older_extras:
        if item[1].id not in pool_ids:
            pool.append(item)
            pool_ids.add(item[1].id)

    selected = []
    picnic_counts = defaultdict(int)
    used_ids = set()

    while len(selected) < MAX_POSTS_PER_REQUEST and len(used_ids) < len(pool):
        slot_num = len(selected) + 1
        want_older_slot = (slot_num % 5 == 0)
        best_idx = -1
        best_val = -1e18
        for i, (score, post, pot, is_new_picnic, is_older) in enumerate(pool):
            if post.id in used_ids:
                continue
            rep_penalty = 0.75 ** picnic_counts[post.picnic]
            val = score * rep_penalty
            if is_new_picnic and pot >= 0.55 and slot_num % 4 == 0:
                val += 0.18
            if want_older_slot and is_older and pot >= 0.32:
                val += 0.35
            if val > best_val:
                best_val = val
                best_idx = i

        if best_idx == -1:
            break
        _, chosen, _, _, _ = pool[best_idx]
        used_ids.add(chosen.id)
        selected.append(chosen.id)
        picnic_counts[chosen.picnic] += 1

    return jsonify(selected), 200


@app.route("/api/feed/react_post", methods=["POST"])
def react_post():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    post_id = request.json.get("post_id")
    weight = request.json.get("weight")
    if post_id is None or weight is None:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(id=uid).first()
    data = load_data(user)

    existing = data.get("posts_reactions")
    if not isinstance(existing, list):
        existing = []

    updated = [
        r for r in existing if not (isinstance(r, dict) and r.get("id") == post_id)
    ] + [{"id": post_id, "w": weight}]

    data["posts_reactions"] = updated[-500:]
    user.data = json.dumps(data)

    # Also feed this explicit like/dislike into the post's daily %likes & %potentiality
    pm = PMessage.query.filter_by(id=int(post_id)).first()
    if pm is not None:
        record_post_event(pm, "like", like_delta=1 if float(weight) > 0 else -1, commit=False)

    db.session.commit()
    return jsonify("Success"), 200
