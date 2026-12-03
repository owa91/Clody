from flask import Blueprint, send_from_directory, abort, render_template, jsonify, request, session
import os
from bs4 import BeautifulSoup
import requests
from ext import *

app = Blueprint("static", "static", static_folder="static")

@app.route("/")
def index():
    return render_template("index.html")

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
    except requests.RequestException as e:
        return jsonify("The page isn't loaded"), 502

    soup = BeautifulSoup(response.text, "html.parser")
    results = []

    for tag in soup.find_all(["iframe", "embed", "object"]):
        results.append({
            "type": tag.name,
            "src": tag.get("src") or tag.get("data"),
            "html": str(tag)
        })

    for blockquote in soup.find_all("blockquote", class_=["twitter-tweet", "instagram-media"]):
        results.append({
            "type": "social-widget",
            "src": None,
            "html": str(blockquote)
        })

    for script in soup.find_all("script", attrs={"data-telegram-post": True}):
        results.append({
            "type": "telegram-post",
            "src": script.get("data-telegram-post"),
            "html": str(script)
        })

    return jsonify({
        "url": target_url,
        "found": len(results) > 0,
        "count": len(results),
        "embeds": results
    })

@app.route("/app/", defaults={"path": ""})
@app.route("/app/<path:path>")
def spa(path):
    full = os.path.join(app.static_folder, path)
    if path and os.path.isfile(full):
        return send_from_directory(app.static_folder, path)
    else:
        return send_from_directory(app.static_folder, "index.html")