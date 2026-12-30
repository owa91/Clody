import time
import re
import os
import json
import xml.etree.ElementTree as ET
from datetime import datetime as dt, timezone
from flask import Blueprint, send_from_directory, abort, render_template, jsonify, request, session, Response
from bs4 import BeautifulSoup
from db import Picnic, PMessage
from ext import check_session
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from io import BytesIO
from PIL import Image
import ipaddress
import socket
import base64
import urllib3
import certifi

app = Blueprint("static", "static", static_folder="static")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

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


def _public_pages():
    yield "https://clody.lol/"
    for picnic in Picnic.query.yield_per(250):
        data = _safe_json(picnic.data)
        if (not picnic.link or picnic.id == 6 or data.get("block_indexing")
                or data.get("is_adult")):
            continue
        canonical = "https://clody.lol/@/" + quote(picnic.link, safe="")
        yield canonical
        if data.get("index_posts"):
            posts = (PMessage.query.filter_by(picnic=picnic.id)
                     .order_by(PMessage.id.desc()).limit(200))
            for post in posts:
                if isinstance(post.content, str) and post.content.strip():
                    yield f"{canonical}?post={post.id}"


_CLIENT_FILES = {
    "windows": "Clody-Setup-{}.exe",
    "android": "Clody-Setup-{}.apk",
}
_RELEASE = r"[0-9]{1,6}\.[0-9]{1,3}\.[0-9]{1,3}"


def _client_version(platform):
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

    payload = request.get_json(silent=True)
    url = request.args.get("url") or (payload.get("url") if isinstance(payload, dict) else None)
    if not isinstance(url, str) or not url or len(url) > 2048:
        return jsonify("Bad Request"), 400
    try:
        final, page = _preview_bytes(url, {"text/html", "application/xhtml+xml"}, 512*1024)
    except (ValueError, OSError, urllib3.exceptions.HTTPError):
        return jsonify("Preview unavailable"), 422
    soup = BeautifulSoup(page, "html.parser")
    tags = {}
    for tag in soup.find_all("meta", content=True):
        name = (tag.get("property") or tag.get("name") or "").lower()
        tags.setdefault(name, " ".join(tag["content"].split()))
    title = (tags.get("og:title") or tags.get("twitter:title")
             or (soup.title.get_text(" ", strip=True) if soup.title else ""))[:160]
    description = (tags.get("og:description") or tags.get("twitter:description")
                   or tags.get("description") or "")[:350]
    image = tags.get("og:image") or tags.get("twitter:image")
    thumbnail = None
    if image:
        try:
            thumbnail = _thumbnail(urljoin(final, image))
        except (ValueError, OSError, urllib3.exceptions.HTTPError, Image.DecompressionBombError, SyntaxError):
            pass
    return jsonify(url=url, title=title, description=description, image=thumbnail,
                   found=bool(title or description or thumbnail), embeds=[])


def _preview_bytes(url, allowed, limit):
    for _ in range(4):
        parts = urlsplit(url)
        secure = parts.scheme == "https"
        port = 443 if secure else 80
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                or parts.port not in (None, port) or len(url)>4096):
            raise ValueError("Invalid URL")
        host = parts.hostname.encode("idna").decode("ascii")
        if not re.fullmatch(r"[a-zA-Z0-9.-]+", host):
            raise ValueError("Invalid host")
        records = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
        address = ipaddress.ip_address(records[0][4][0])
        if not address.is_global or address.is_multicast:
            raise ValueError("Private destination")
        if secure:
            pool = urllib3.HTTPSConnectionPool(str(address), port, server_hostname=host,
                                               assert_hostname=host, cert_reqs="CERT_REQUIRED",
                                               ca_certs=certifi.where())
        else:
            pool = urllib3.HTTPConnectionPool(str(address), port)
        try:
            path = urlunsplit(("", "", parts.path or "/", parts.query, ""))
            response = pool.urlopen("GET", path, headers={"Host": host, "Accept-Encoding": "identity",
                                    "User-Agent": "ClodyLinkPreview/1.0"}, redirect=False, retries=False,
                                    timeout=urllib3.Timeout(connect=2, read=3), preload_content=False)
            try:
                if response.status in (301,302,303,307,308) and response.headers.get("Location"):
                    url = urljoin(url, response.headers["Location"])
                    continue
                mime = response.headers.get("Content-Type","").split(";")[0].lower().strip()
                if response.status != 200 or mime not in allowed or response.headers.get("Content-Encoding","identity") != "identity":
                    raise ValueError("Invalid preview")
                return url, response.read(limit, decode_content=False)
            finally:
                response.close()
        finally:
            pool.close()
    raise ValueError("Redirect limit")


def _thumbnail(url):
    _, raw = _preview_bytes(url, {"image/jpeg","image/png","image/webp","image/gif"}, 2*1024*1024)
    with Image.open(BytesIO(raw), formats=["JPEG","PNG","WEBP","GIF"]) as image:
        if image.width * image.height > 8000000:
            return None
        image.thumbnail((640,360))
        out = BytesIO()
        image.convert("RGB").save(out, "JPEG", quality=78)
        return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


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
    rules = ("User-agent: *\nAllow: /\nDisallow: /admin/\nDisallow: /api/\n"
             "Disallow: /search/\nSitemap: https://clody.lol/sitemap.xml\n")
    return Response(rules, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap_xml():
    pages = list(_public_pages())
    size = 10000
    count = (len(pages) + size - 1) // size
    part = request.args.get("part", type=int)
    if part is not None and not 1 <= part <= count:
        abort(404)
    index = count > 1 and part is None
    root = ET.Element("sitemapindex" if index else "urlset",
                      xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")
    offset = ((part or 1) - 1) * size
    urls = ([f"https://clody.lol/sitemap.xml?part={i+1}" for i in range(count)]
            if index else pages[offset:offset+size])
    for url in urls:
        entry = ET.SubElement(root, "sitemap" if index else "url")
        ET.SubElement(entry, "loc").text = url
    response = Response(ET.tostring(root, encoding="utf-8", xml_declaration=True), mimetype="application/xml")
    response.cache_control.public = True
    response.cache_control.max_age = 300
    response.add_etag()
    return response.make_conditional(request)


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
        allow_indexing = allow_indexing and index_posts
        pm = PMessage.query.filter_by(id=focus_post_id, picnic=picnic.id).first()
        if pm is None:
            abort(404)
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
        f"https://clody.lol/@/{quote(picnic.link, safe='')}?post={focus_post.id}"
        if focus_post is not None
        else f"https://clody.lol/@/{quote(picnic.link, safe='')}"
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
