import time
import threading
import re
import os
import json
import xml.etree.ElementTree as ET
from datetime import datetime as dt, timezone
from flask import Blueprint, send_from_directory, abort, render_template, jsonify, request, session, send_file
from bs4 import BeautifulSoup
import requests
from db import Picnic, PMessage
from ext import *

app = Blueprint("static", "static", static_folder="static")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITEMAP_PATH = os.path.join(BASE_DIR, "sitemap.xml")
ROBOTS_PATH = os.path.join(BASE_DIR, "robots.txt")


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


def save_sitemap(filepath: str, urls: list[dict]):
    urlset = ET.Element(
        "urlset",
        {
            "xmlns": "http://www.sitemaps.org/schemas/sitemap/0.9",
            "xmlns:news": "http://www.google.com/schemas/sitemap-news/0.9",
        },
    )

    for item in urls:
        url_el = ET.SubElement(urlset, "url")
        ET.SubElement(url_el, "loc").text = item["loc"]

        if item.get("lastmod"):
            ET.SubElement(url_el, "lastmod").text = item["lastmod"]

        if item.get("news"):
            news_data = item["news"]
            news_el = ET.SubElement(url_el, "news:news")

            pub_el = ET.SubElement(news_el, "news:publication")
            ET.SubElement(pub_el, "news:name").text = news_data["publication_name"]
            ET.SubElement(pub_el, "news:language").text = news_data["language"]

            ET.SubElement(news_el, "news:publication_date").text = news_data["publication_date"]
            ET.SubElement(news_el, "news:title").text = news_data["title"]

    ET.indent(urlset, space="  ")
    tree = ET.ElementTree(urlset)
    tree.write(filepath, encoding="utf-8", xml_declaration=True)


def build_sitemap_file():
    now = dt.now()
    today_iso = now.strftime("%Y-%m-%d")

    data = [
        {"loc": "https://clody.lol/", "lastmod": today_iso},
        {"loc": "https://clody.lol/bots_panel", "lastmod": today_iso},
        {"loc": "https://clody.lol/app/", "lastmod": today_iso},
    ]

    for picnic in Picnic.query.all():
        if picnic.id == 6: continue

        p_data = _safe_json(picnic.data)
        if p_data.get("block_indexing", False) or p_data.get("is_adult", False) or not picnic.link:
            continue

        data.append(
            {
                "loc": f"https://clody.lol/@/{picnic.link}",
                "lastmod": today_iso,
            }
        )

        if p_data.get("index_posts", False):
            lang = p_data.get("lang") or "ru"
            posts = (
                PMessage.query.filter_by(picnic=picnic.id)
                .order_by(PMessage.id.desc())
                .limit(200)
                .all()
            )
            for post in posts:
                raw_text = (post.content or "").strip() if isinstance(post.content, str) else ""
                if not raw_text:
                    continue
                short_title = raw_text[:150] + ("..." if len(raw_text) > 150 else "")
                pub_iso = dt.fromtimestamp(post.created_at or time.time(), tz=timezone.utc).isoformat()
                data.append(
                    {
                        "loc": f"https://clody.lol/@/{picnic.link}?post={post.id}",
                        "news": {
                            "publication_name": f"{picnic.name} - Clody",
                            "language": lang,
                            "publication_date": pub_iso,
                            "title": short_title,
                        },
                    }
                )

    save_sitemap(SITEMAP_PATH, data)


_CLIENT_FILES = {
    "windows": "Clody-Setup-{}.exe",
    "android": "Clody-Setup-{}.apk",
    "linux": "Clody-{}-x86_64.AppImage",
}
_RELEASE = r"[0-9]{1,6}\.[0-9]{1,3}\.[0-9]{1,3}"


def _client_version(platform):
    # VERSION also drives /api/version. During rollout keep serving the last
    # published build for each platform until its replacement is available.
    current = os.getenv("VERSION", "").strip()
    if not re.fullmatch(_RELEASE, current):
        return None
    pattern = _CLIENT_FILES[platform]
    folder = os.path.join(BASE_DIR, "static")
    if os.path.isfile(os.path.join(folder, pattern.format(current))):
        return current

    def parts(value):
        return tuple(map(int, value.split(".")))

    prefix, suffix = pattern.split("{}")
    versions = []
    with os.scandir(folder) as files:
        for entry in files:
            if entry.name.startswith(prefix) and entry.name.endswith(suffix):
                value = entry.name[len(prefix):-len(suffix)]
                if re.fullmatch(_RELEASE, value) and parts(value) <= parts(current) and entry.is_file():
                    versions.append(value)
    return max(versions, key=parts, default=None)


@app.route("/download/<platform>")
def download_client(platform):
    if platform not in _CLIENT_FILES:
        abort(404)
    version = _client_version(platform)
    if not version:
        abort(404)
    filename = _CLIENT_FILES[platform].format(version)
    return send_from_directory(os.path.join(BASE_DIR, "static"), filename,
                               as_attachment=True, conditional=True, max_age=0)


@app.route("/")
def index():
    return render_template("index.html", windows_version=_client_version("windows"),
                           android_version=_client_version("android"),
                           is_android="android" in request.user_agent.string.lower())


@app.route("/api/get_embed", methods=["GET", "POST"])
def scan_embeds():
    uid = check_session(session, allow_bots=True)
    if not uid:
        return jsonify("Not Authorized"), 400

    target_url = request.args.get("url") or (request.get_json(silent=True) or {}).get("url")
    if not target_url:
        return jsonify("Bad Request"), 400

    try:
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        response = requests.get(target_url, headers=headers, timeout=10)
        response.raise_for_status()
    except requests.RequestException:
        return jsonify("The page isn't loaded"), 502

    soup = BeautifulSoup(response.text, "html.parser")
    results = []

    for tag in soup.find_all(["iframe", "embed", "object"]):
        results.append(
            {
                "type": tag.name,
                "src": tag.get("src") or tag.get("data"),
                "html": str(tag),
            }
        )

    for blockquote in soup.find_all("blockquote", class_=["twitter-tweet", "instagram-media"]):
        results.append({"type": "social-widget", "src": None, "html": str(blockquote)})

    for script in soup.find_all("script", attrs={"data-telegram-post": True}):
        results.append(
            {
                "type": "telegram-post",
                "src": script.get("data-telegram-post"),
                "html": str(script),
            }
        )

    return jsonify(
        {
            "url": target_url,
            "found": len(results) > 0,
            "count": len(results),
            "embeds": results,
        }
    )


@app.route("/app/Clody-Setup-<artifact>")
def client_release(artifact):
    if not re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,3}\.[0-9]{1,3}\.(exe|apk)(\.sha256)?", artifact):
        abort(404)
    return send_from_directory(os.path.join(BASE_DIR, "static"), "Clody-Setup-" + artifact,
                               as_attachment=True, conditional=True)


@app.route("/app/", defaults={"path": ""})
@app.route("/app/<path:path>")
def spa(path):
    full = os.path.join(app.static_folder, path)
    if path and os.path.isfile(full):
        return send_from_directory(app.static_folder, path)
    return send_from_directory(app.static_folder, "index.html")


@app.route("/robots.txt")
def robotstxt():
    return send_file(ROBOTS_PATH, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap_xml():
    if not os.path.isfile(SITEMAP_PATH):
        try:
            build_sitemap_file()
        except Exception:
            pass
    if not os.path.isfile(SITEMAP_PATH):
        abort(404)
    return send_file(SITEMAP_PATH, mimetype="application/xml")


@app.record_once
def st_app(state):
    flask_app = state.app

    def building_xml():
        while True:
            try:
                with flask_app.app_context():
                    build_sitemap_file()
            except Exception as e:
                print(f"[sitemap] build failed: {e}")
            time.sleep(60 * 60)

    thread = threading.Thread(target=building_xml, daemon=True)
    thread.start()


def _first_image_url(picnic_id, cdn_list):
    for f in (cdn_list or []):
        if not isinstance(f, str):
            continue
        low = f.lower().split("?")[0]
        if any(low.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif")):
            if f.startswith("http://") or f.startswith("https://"):
                return f
            return f"https://clody.lol/cdn/picnics/{picnic_id}/{f}"
    return None


@app.route("/@/<link>")
def relink(link):
    picnic = Picnic.query.filter_by(link=link).first()
    if picnic is None:
        abort(404)

    p_data = _safe_json(picnic.data)
    description = (p_data.get("description") or "").strip()
    is_adult = bool(p_data.get("is_adult", False))
    block_indexing = bool(p_data.get("block_indexing", False))
    index_posts = bool(p_data.get("index_posts", False))
    lang = p_data.get("lang") or "ru"
    allow_indexing = (not block_indexing) and (not is_adult)

    focus_post_id = request.args.get("post", type=int)
    focus_post = None
    focus_post_image = None
    focus_post_iso = None
    focus_post_title = None

    if focus_post_id is not None and not is_adult:
        pm = PMessage.query.filter_by(id=focus_post_id, picnic=picnic.id).first()
        if pm is not None:
            raw_text = (pm.content or "").strip() if isinstance(pm.content, str) else ""
            focus_post = pm
            focus_post_title = (raw_text[:110] + ("…" if len(raw_text) > 110 else "")) if raw_text else f"{picnic.name} — пост #{pm.id}"
            focus_post_image = _first_image_url(picnic.id, pm.cdn)
            focus_post_iso = dt.fromtimestamp(pm.created_at or time.time(), tz=timezone.utc).isoformat()

    initial_posts = []
    if not is_adult:
        rows = (
            PMessage.query.filter_by(picnic=picnic.id)
            .order_by(PMessage.id.desc())
            .limit(12)
            .all()
        )
        for m in rows:
            txt = (m.content or "").strip() if isinstance(m.content, str) else ""
            initial_posts.append(
                {
                    "id": m.id,
                    "content": txt,
                    "image": _first_image_url(picnic.id, m.cdn),
                    "created_at": m.created_at or 0,
                    "created_iso": dt.fromtimestamp(m.created_at or time.time(), tz=timezone.utc).isoformat(),
                }
            )

    avatar_url = f"https://clody.lol/cdn/avatar/{picnic.avatar}" if picnic.avatar else "https://clody.lol/favicon.ico"
    canonical_url = (
        f"https://clody.lol/@/{picnic.link}?post={focus_post.id}"
        if focus_post is not None
        else f"https://clody.lol/@/{picnic.link}"
    )

    if focus_post is not None:
        page_title = f"{focus_post_title} — {picnic.name} | Clody"
        meta_desc = (
            f"{(focus_post.content or '').strip()[:155]} — {picnic.name} на Clody"
            if (focus_post.content or "").strip()
            else f"{picnic.name} — Пикник в Clody"
        )
    else:
        page_title = f"{picnic.name} - Пикники в Clody" if lang == "ru" else f"{picnic.name} - Picnics on Clody"
        if lang == "ru":
            base_desc = description or f"Новости и публикации сообщества {picnic.name}"
            meta_desc = f"{base_desc}. Это пикник (канал) в Clody — платформе для сообществ"
        else:
            base_desc = description or f"Latest news and stories from {picnic.name}"
            meta_desc = f"{base_desc}. This is a picnic (channel) on Clody. Clody — a community platform"

    return render_template(
        "picnic_overview.html",
        picnic=picnic,
        name=picnic.name,
        description=description,
        members_count=len(picnic.members or []),
        is_original=bool(p_data.get("original")),
        is_adult=is_adult,
        allow_indexing=allow_indexing,
        index_posts=index_posts,
        lang=lang,
        avatar_url=avatar_url,
        canonical_url=canonical_url,
        page_title=page_title,
        meta_desc=meta_desc,
        focus_post=focus_post,
        focus_post_title=focus_post_title,
        focus_post_image=focus_post_image,
        focus_post_iso=focus_post_iso,
        initial_posts=initial_posts,
    )
