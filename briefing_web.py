"""Serve the local Ad Rem Project Briefing editor."""

import argparse
import html
import re
import sqlite3
from contextlib import closing
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from ad_rem import WorkflowError
from briefing import (
    NODE_LABELS, Briefing, Node, VersionConflict, connect, get_source, get_workflow,
    initialize, run_briefing, save_workflow,
)


def escape(value) -> str:
    return html.escape(str(value), quote=True)


def page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · Ad Rem</title>
<link rel="stylesheet" href="/style.css">
</head>
<body>
<header class="masthead">
  <a class="brand" href="/">Ad Rem</a>
  <span>Stateboard replay</span>
</header>
<main>{body}</main>
</body>
</html>"""


def records(title: str, items: list[dict]) -> str:
    rows = []
    for item in items:
        row_title = escape(item["title"])
        meta = escape(item["front"])
        if "owner" in item:
            meta += " · " + escape(item["owner"])
        else:
            meta += " · " + escape(item["observed_on"])
        rows.append(f"""<li>
<details><summary><span class="record-title">{row_title}</span><span class="meta">{meta}</span></summary>
<p>{escape(item["reason"])}</p>
<a href="/sources/{item["evidence_id"]}">View source <span aria-hidden="true">↗</span></a>
</details>
</li>""")
    contents = f'<ul class="records">{"".join(rows)}</ul>' if rows else '<p class="empty">No records in this view.</p>'
    return f'<section aria-label="{escape(title)}"><h3>{escape(title)} <span>{len(items)}</span></h3>{contents}</section>'


def editor(db, saved: Briefing, draft: Briefing, *, notice: str = "", error: bool = False) -> str:
    result = run_briefing(db, draft)
    trace = "".join(
        f'<li><span>{escape(item["title"])}</span><span>{item["count"]} included</span></li>'
        for item in result["trace"]
    )
    status = ""
    if notice:
        role = "alert" if error else "status"
        status = f'<p class="notice" role="{role}">{escape(notice)}</p>'
    if draft != saved:
        state = "Draft preview"
    else:
        state = f"Version {saved.version}"
    return page("Project Briefing", f"""
<section class="heading">
  <p class="eyebrow">Workflow editor</p>
  <h1>Project Briefing</h1>
  <p>Review open commitments and recent activity as of <time datetime="{result['as_of']}">November 30, 2026</time>.</p>
</section>
{status}
<div class="layout">
  <section class="panel config" aria-labelledby="steps-title">
    <h2 id="steps-title">Workflow steps</h2>
    <form method="post" action="/">
      <input type="hidden" name="version" value="{saved.version}">
      <ol class="steps">
        <li><h3>{NODE_LABELS[Node.OPEN]}</h3><p>Include all open commitments, regardless of age.</p></li>
        <li>
          <h3>{NODE_LABELS[Node.RECENT]}</h3>
          <label for="days">Activity window</label>
          <div class="input-row"><input id="days" name="days" type="number" required inputmode="numeric"
            min="1" max="365" value="{draft.recent_days}" aria-describedby="window-unit">
            <span id="window-unit">days</span></div>
        </li>
        <li><h3>{NODE_LABELS[Node.ASSEMBLE]}</h3><p>Combine both results with reasons and sources.</p></li>
      </ol>
      <div class="actions">
        <button name="action" value="preview">Preview</button>
        <button class="primary" name="action" value="save">Save and run</button>
        <a href="/">Reset draft</a>
      </div>
    </form>
  </section>
  <section class="panel output" aria-labelledby="output-title">
    <div class="output-heading"><h2 id="output-title">Briefing</h2><span class="version">{state}</span></div>
    {records("Open commitments", result[Node.OPEN])}
    {records("Recent activity", result[Node.RECENT])}
    <details class="trace"><summary>Run trace</summary><ol>{trace}</ol></details>
  </section>
</div>
""")


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, status=HTTPStatus.OK, media="text/html; charset=utf-8"):
        content = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(content)

    def check_host(self):
        expected = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != expected:
            self.send_error(HTTPStatus.FORBIDDEN)
            return False
        return True

    def do_GET(self):
        if not self.check_host():
            return
        if self.path == "/style.css":
            self.reply(self.server.stylesheet, media="text/css; charset=utf-8")
            return
        source_path = re.fullmatch(r"/sources/([0-9]{1,18})", self.path)
        with closing(connect(self.server.db_path)) as db:
            if self.path == "/":
                current = get_workflow(db)
                self.reply(editor(db, current, current))
                return
            if source_path:
                source = get_source(db, int(source_path[1]))
                if source:
                    self.reply(page("Source record", f"""
<p class="back"><a href="/">← Project Briefing</a></p>
<section class="panel source">
<p class="eyebrow">Replay fixture · {escape(source["source"])}</p>
<h1>{escape(source["front"])}</h1>
<p>{escape(source["summary"])}</p>
<dl><dt>Observed</dt><dd>{escape(source["observed_on"])}</dd>
<dt>Source reference</dt><dd>{escape(source["source_ref"])}</dd></dl>
</section>"""))
                    return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        if not self.check_host():
            return
        if self.path != "/":
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}":
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            self.send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        with closing(connect(self.server.db_path)) as db:
            current = get_workflow(db)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1024:
                    raise ValueError
                form = parse_qs(self.rfile.read(length).decode("utf-8"), max_num_fields=3)
                draft = Briefing(int(form["version"][0]), int(form["days"][0]))
                action = form["action"][0]
                if action not in ("preview", "save"):
                    raise ValueError
            except (ValueError, KeyError) as exc:
                msg = str(exc) if isinstance(exc, WorkflowError) else "Enter a valid activity window and try again."
                self.reply(editor(db, current, current, notice=msg, error=True), HTTPStatus.BAD_REQUEST)
                return
            try:
                if draft.version != current.version:
                    raise VersionConflict("Another window saved this workflow. Reopen it to make your change.")
                if action == "save":
                    save_workflow(db, draft)
                    self.send_response(HTTPStatus.SEE_OTHER)
                    self.send_header("Location", "/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.reply(editor(db, current, draft))
            except VersionConflict as exc:
                current = get_workflow(db)
                self.reply(editor(db, current, current, notice=str(exc), error=True), HTTPStatus.CONFLICT)


def create_server(db_path, port):
    with closing(connect(db_path)) as db:
        initialize(db)
    stylesheet = Path(__file__).with_name("briefing.css").read_text(encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.db_path = db_path
    server.stylesheet = stylesheet
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", type=Path, default=Path("ad-rem-briefing.sqlite"))
    args = parser.parse_args()
    try:
        with create_server(args.db.resolve(), args.port) as server:
            print(f"Ad Rem is open at http://127.0.0.1:{server.server_port}/", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return
    except (OSError, sqlite3.Error, WorkflowError) as exc:
        parser.exit(1, f"ad_rem: {exc}\n")


if __name__ == "__main__":
    main()
