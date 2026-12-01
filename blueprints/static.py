from flask import Blueprint, send_from_directory, abort, render_template
import os

app = Blueprint("static", "static", static_folder="static")

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/app/", defaults={"path": ""})
@app.route("/app/<path:path>")
def spa(path):
    full = os.path.join(app.static_folder, path)
    if path and os.path.isfile(full):
        return send_from_directory(app.static_folder, path)
    else:
        return send_from_directory(app.static_folder, "index.html")