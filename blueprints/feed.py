from flask import Blueprint, request, session, jsonify
from ext import *
from db import *
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from scipy.sparse import hstack
import json
import math
import time
from collections import defaultdict

app = Blueprint("feed", "feed")

MAX_POSTS_PER_REQUEST = 25

# Reaction emojis treated as positive/negative sentiment for implicit preference signals
POSITIVE_REACTIONS = {
    "👍", "❤️", "♥️", "🔥", "🎉", "👏", "😍", "🤩", "💯", "😂", "✨", "🙌", "🥳", "💖", "😊", "👌",
}
NEGATIVE_REACTIONS = {
    "👎", "💩", "😡", "🤬", "🤮", "😢", "💔", "😒", "🙄", "😤",
}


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


def _post_text(post, picnic_meta):
    parts = []
    if isinstance(post.content, str) and post.content.strip():
        parts.append(post.content.strip())
    if picnic_meta:
        name = picnic_meta.get("name") or ""
        desc = picnic_meta.get("description") or ""
        if name:
            parts.append(name)
        if desc:
            parts.append(desc)
    return " ".join(parts).strip()


def _freshness_score(created_at, now_ts):
    if not created_at:
        return 0.25
    age_hours = max(0.0, (now_ts - float(created_at)) / 3600.0)
    # Two-stage decay: sharp boost for very fresh (<24h), gentle tail for evergreen posts
    fast = math.exp(-age_hours / 36.0)
    slow = math.exp(-age_hours / 336.0)
    return 0.65 * fast + 0.35 * slow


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

    # Explicit feed reactions (with recency order)
    reactions_list = data.get("posts_reactions") or []
    explicit_weights = {}
    explicit_recency = {}
    if isinstance(reactions_list, list):
        total_r = max(1, len(reactions_list))
        for idx, r in enumerate(reactions_list):
            if isinstance(r, dict) and "id" in r and "w" in r:
                pid = int(r["id"])
                explicit_weights[pid] = float(r["w"])
                # Newer entries in the list carry slightly stronger recency weight (0.65 -> 1.0)
                explicit_recency[pid] = 0.65 + 0.35 * ((idx + 1) / total_r)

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
            "member_count": max(1, len(members)),
        }

    # Load all picnic posts
    all_posts = PMessage.query.all()
    if not all_posts:
        return jsonify([]), 200

    post_by_id = {p.id: p for p in all_posts}

    # Aggregate global engagement signals (reactions & comments) in bulk
    all_reactions = Reaction.query.filter_by(ispicnic=True).all()
    post_pos_reacts = defaultdict(int)
    post_neg_reacts = defaultdict(int)
    user_item_prefs = defaultdict(dict)  # other_uid -> {post_id: weight}
    friend_liked_posts = defaultdict(int)

    for r in all_reactions:
        if r.emoji in NEGATIVE_REACTIONS:
            w = -1.0
            post_neg_reacts[r.message] += 1
        elif r.emoji in POSITIVE_REACTIONS:
            w = 1.5
            post_pos_reacts[r.message] += 1
        else:
            w = 0.9
            post_pos_reacts[r.message] += 1

        prev_w = user_item_prefs[r.author].get(r.message, 0.0)
        user_item_prefs[r.author][r.message] = prev_w + w
        if r.author in friends and w > 0:
            friend_liked_posts[r.message] += 1

    # Merge explicit feed reactions for all users (lightweight collaborative filtering signal)
    all_users = User.query.all()
    for u in all_users:
        if u.isbot:
            continue
        ud = load_data(u)
        ureacts = ud.get("posts_reactions") or []
        if not isinstance(ureacts, list):
            continue
        for r in ureacts[-120:]:
            if isinstance(r, dict) and "id" in r and "w" in r:
                pid = int(r["id"])
                w = float(r["w"])
                user_item_prefs[u.id][pid] = user_item_prefs[u.id].get(pid, 0.0) + w
                if u.id in friends and w > 0:
                    friend_liked_posts[pid] += 1

    all_comments = Comment.query.all()
    post_comment_counts = defaultdict(int)
    user_commented_posts = set()
    user_commented_picnics = defaultdict(int)
    for c in all_comments:
        post_comment_counts[c.message] += 1
        if c.author == uid:
            user_commented_posts.add(c.message)
            user_commented_picnics[c.picnic] += 1

    # Build current user's unified preference map: post_id -> signed weight
    my_prefs = dict(user_item_prefs.get(uid, {}))
    for pid, w in explicit_weights.items():
        rec = explicit_recency.get(pid, 1.0)
        my_prefs[pid] = my_prefs.get(pid, 0.0) + w * 1.4 * rec
    for pid in user_commented_posts:
        my_prefs[pid] = my_prefs.get(pid, 0.0) + 1.2

    # Build picnic & author affinity profiles from user's interactions
    picnic_affinity = defaultdict(float)
    author_affinity = defaultdict(float)
    for pid, w in my_prefs.items():
        p = post_by_id.get(pid)
        if p is None:
            continue
        picnic_affinity[p.picnic] += w
        author_affinity[p.author] += w

    # 1. Content similarity (Russian-aware word + char_wb TF-IDF over post + picnic context)
    content_scores = np.zeros(len(all_posts), dtype=np.float64)
    if my_prefs:
        corpus = [_post_text(p, picnic_info.get(p.picnic)) for p in all_posts]
        has_text = any(bool(t) for t in corpus)
        if has_text:
            try:
                word_vec = TfidfVectorizer(
                    ngram_range=(1, 2),
                    max_features=8000,
                    sublinear_tf=True,
                    min_df=1,
                )
                char_vec = TfidfVectorizer(
                    analyzer="char_wb",
                    ngram_range=(3, 5),
                    max_features=12000,
                    sublinear_tf=True,
                    min_df=1,
                )
                w_mat = word_vec.fit_transform(corpus)
                c_mat = char_vec.fit_transform(corpus)
                tfidf_matrix = hstack([w_mat * 0.6, c_mat * 0.4]).tocsr()

                profile = np.zeros(tfidf_matrix.shape[1], dtype=np.float64)
                used_any = False
                for idx, p in enumerate(all_posts):
                    w = my_prefs.get(p.id)
                    if w:
                        row = tfidf_matrix[idx].toarray()[0]
                        profile += w * row
                        used_any = True

                norm = np.linalg.norm(profile)
                if used_any and norm > 1e-9:
                    profile /= norm
                    content_scores = cosine_similarity(profile.reshape(1, -1), tfidf_matrix)[0]
            except ValueError:
                pass

    # 2. Collaborative filtering (User-User cosine similarity on shared post reactions)
    collab_scores = defaultdict(float)
    if my_prefs:
        my_norm = math.sqrt(sum(v * v for v in my_prefs.values()))
        if my_norm > 1e-9:
            sim_users = []
            for other_uid, other_prefs in user_item_prefs.items():
                if other_uid == uid or other_uid in enemies or not other_prefs:
                    continue
                dot = 0.0
                for pid, w in my_prefs.items():
                    ow = other_prefs.get(pid)
                    if ow:
                        dot += w * ow
                if dot <= 0:
                    continue
                other_norm = math.sqrt(sum(v * v for v in other_prefs.values()))
                if other_norm <= 1e-9:
                    continue
                sim = dot / (my_norm * other_norm)
                if other_uid in friends:
                    sim *= 1.35
                sim_users.append((sim, other_prefs))

            sim_users.sort(key=lambda x: x[0], reverse=True)
            for sim, other_prefs in sim_users[:25]:
                for pid, ow in other_prefs.items():
                    if pid not in my_prefs:
                        collab_scores[pid] += sim * ow

    max_collab = max((abs(v) for v in collab_scores.values()), default=1.0) or 1.0

    # 3. Combine all signals per candidate post
    seen_post_ids = set(explicit_weights.keys()) | client_excluded
    now_ts = time.time()
    candidates = []

    for idx, post in enumerate(all_posts):
        if post.id in seen_post_ids:
            continue
        if post.picnic in banned_picnics:
            continue
        if post.author in enemies:
            continue

        pinfo = picnic_info.get(post.picnic, {"member_count": 1, "original": False})
        member_count = pinfo["member_count"]

        # Content signal [-1, 1]
        s_content = float(content_scores[idx])

        # Collaborative signal [-1, 1]
        s_collab = math.tanh(collab_scores.get(post.id, 0.0) / max(1.0, max_collab * 0.6))

        # Picnic & Author affinity [-1, 1]
        raw_p_aff = picnic_affinity.get(post.picnic, 0.0) + 0.6 * user_commented_picnics.get(post.picnic, 0)
        s_picnic = math.tanh(raw_p_aff / 3.0)
        if post.picnic in joined_picnics:
            s_picnic += 0.28
        if friends_picnic_counts.get(post.picnic, 0) > 0:
            s_picnic += min(0.25, 0.1 * friends_picnic_counts[post.picnic])
        s_author = math.tanh(author_affinity.get(post.author, 0.0) / 3.0)
        s_affinity = 0.72 * s_picnic + 0.28 * s_author

        # Global engagement & quality [0, 1.3]
        pos_r = post_pos_reacts.get(post.id, 0)
        neg_r = post_neg_reacts.get(post.id, 0)
        comments = post_comment_counts.get(post.id, 0)
        reads = len(post.read or [])
        net_eng = max(0.0, pos_r * 1.5 + comments * 2.2 + reads * 0.25 - neg_r * 1.8)
        # Engagement rate relative to picnic size + absolute popularity
        eng_abs = math.log1p(net_eng) / 4.5
        eng_rate = math.log1p(net_eng / math.sqrt(member_count)) / 3.0
        media_bonus = 0.12 if (post.cdn and len(post.cdn) > 0) else 0.0
        original_bonus = 0.08 if pinfo["original"] else 0.0
        friend_post_bonus = min(0.35, 0.18 * friend_liked_posts.get(post.id, 0))
        s_quality = min(1.3, 0.55 * eng_abs + 0.45 * eng_rate + media_bonus + original_bonus + friend_post_bonus)

        # Freshness [0, 1]
        s_fresh = _freshness_score(post.created_at, now_ts)

        # Unread bonus so user sees posts they haven't opened yet
        already_read = uid in (post.read or [])
        unread_mult = 0.72 if already_read else 1.0

        # Final blended score (gracefully adapts between cold-start and warm user)
        if my_prefs:
            base_score = (
                0.30 * s_content
                + 0.20 * s_collab
                + 0.22 * s_affinity
                + 0.16 * s_quality
                + 0.12 * s_fresh
            )
        else:
            base_score = (
                0.35 * s_fresh
                + 0.40 * s_quality
                + 0.25 * s_affinity
            )

        # Multiplicative freshness floor so ancient posts don't crowd out fresh content
        final_score = (base_score + 0.35) * (0.45 + 0.55 * s_fresh) * unread_mult

        # Small deterministic-ish jitter per user+hour so refreshing feels alive without chaos
        jitter = ((hash((uid, post.id, int(now_ts // 1800))) & 0xFFFF) / 65535.0) * 0.03
        candidates.append((final_score + jitter, post, s_quality, post.picnic not in joined_picnics))

    if not candidates:
        return jsonify([]), 200

    # 4. Diversity-aware greedy selection + discovery slots for new picnics
    candidates.sort(key=lambda x: x[0], reverse=True)
    pool = candidates[: max(MAX_POSTS_PER_REQUEST * 6, 150)]

    selected = []
    picnic_counts = defaultdict(int)
    discovery_budget = max(3, MAX_POSTS_PER_REQUEST // 6)
    discovery_used = 0
    used_ids = set()

    while len(selected) < MAX_POSTS_PER_REQUEST and len(used_ids) < len(pool):
        # Every ~5th slot, encourage a high-quality discovery post from an unjoined picnic
        want_discovery = (
            discovery_used < discovery_budget
            and len(selected) > 0
            and (len(selected) + 1) % 5 == 0
        )

        best_idx = -1
        best_val = -1e18

        for i, (score, post, quality, is_new_picnic) in enumerate(pool):
            if post.id in used_ids:
                continue
            # Penalize repeating the same picnic in the same batch (diminishing returns)
            rep_penalty = 0.76 ** picnic_counts[post.picnic]
            val = score * rep_penalty
            if want_discovery and is_new_picnic:
                val += 0.22 + 0.15 * quality
            if val > best_val:
                best_val = val
                best_idx = i

        if best_idx == -1:
            break

        _, chosen_post, _, is_new = pool[best_idx]
        used_ids.add(chosen_post.id)
        selected.append(chosen_post.id)
        picnic_counts[chosen_post.picnic] += 1
        if is_new:
            discovery_used += 1

    return jsonify(selected), 200


@app.route("/api/feed/react_post", methods=["POST"])
def react_post():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    post = request.json.get("post_id")
    weight = request.json.get("weight")
    if post is None or weight is None:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(id=uid).first()
    data = load_data(user)

    existing = data.get("posts_reactions")
    if not isinstance(existing, list):
        existing = []

    updated = [
        r for r in existing if not (isinstance(r, dict) and r.get("id") == post)
    ] + [{"id": post, "w": weight}]

    # Keep the most recent 500 feed reactions so user.data stays fast and fresh
    data["posts_reactions"] = updated[-500:]

    user.data = json.dumps(data)
    db.session.commit()

    return jsonify("Success"), 200
