"""USAID's archive editions (2012-2017.usaid.gov and 2017-2020.usaid.gov), rebuilt from Wayback Machine captures.

Every page and file is served exactly as the Wayback Machine captured it; only links are rewritten as it is served, and a
notice bar is added saying where it came from. Anything not copied is sent to the Wayback Machine's own copy.
Flask, served under a path prefix (X-Forwarded-Prefix).
"""
import json, os, re, sqlite3, threading, urllib.parse
from markupsafe import Markup, escape
from flask import Flask, render_template, request, abort, redirect, Response, send_file, url_for, jsonify
import rebuilt_strip  # the shared "USAID, Rebuilt" bar; owned by the usaid-rebuilt repo, do not edit the copy here

DATA = os.environ.get("UA_DATA", "/Volumes/8tb-ext/data/usaid-archives")
COPYDB = os.path.join(DATA, "copy.db")
SEARCHDB = os.path.join(DATA, "search.db")
SITE = os.environ.get("UA_SITE", "archives")
HERE = "usaid-archives" if SITE == "archives" else "usaid-" + SITE  # this site's name on the studio, for the shared bar
SITES = {
    "archives": {
        "2012-2017": {"host": "2012-2017.usaid.gov", "years": "2012–2017", "label": "the 2012–2017 archive"},
        "2017-2020": {"host": "2017-2020.usaid.gov", "years": "2017–2020", "label": "the 2017–2020 archive"},
    },
    "www": {
        "2025": {"host": "www.usaid.gov", "years": "January 19, 2025", "label": "usaid.gov"},
    },
}
EDITIONS = SITES[SITE]
# Where uncopied addresses go: the last capture before each site went offline.
FALLBACK_TS = {"archives": "20250201000000", "www": "20250119000000"}[SITE]
# Links between the USAID rebuilds on this server: send them to each other instead of to dead addresses.
SIBLINGS = {"2012-2017.usaid.gov": "/usaid-archives/2012-2017", "2017-2020.usaid.gov": "/usaid-archives/2017-2020",
            "www.usaid.gov": "/usaid-www/2025", "usaid.gov": "/usaid-www/2025"}
HOSTS = {e["host"]: k for k, e in EDITIONS.items()}
if "www.usaid.gov" in HOSTS:
    HOSTS["usaid.gov"] = HOSTS["www.usaid.gov"]
WB = "https://web.archive.org/web/"
PER = 40
app = Flask(__name__, template_folder="templates" if SITE == "archives" else "templates_" + SITE)
app.jinja_env.globals.update(rebuilt_css=Markup(rebuilt_strip.css_tag()), rebuilt_strip=Markup(rebuilt_strip.html(HERE)))


class Prefix:
    def __init__(self, wsgi):
        self.wsgi = wsgi

    def __call__(self, env, start):
        p = env.get("HTTP_X_FORWARDED_PREFIX", "")
        if p:
            env["SCRIPT_NAME"] = p.rstrip("/")
        return self.wsgi(env, start)


app.wsgi_app = Prefix(app.wsgi_app)
_local = threading.local()


def cdb():
    c = getattr(_local, "c", None)
    if c is None:
        c = _local.c = sqlite3.connect(f"file:{COPYDB}?mode=ro", uri=True, check_same_thread=False, timeout=10)
        c.row_factory = sqlite3.Row
    return c


def sdb():
    c = getattr(_local, "s", None)
    if c is None and os.path.exists(SEARCHDB):
        c = _local.s = sqlite3.connect(f"file:{SEARCHDB}?mode=ro", uri=True, check_same_thread=False, timeout=10)
        c.row_factory = sqlite3.Row
    return c


MO = ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
      "December"]


@app.template_filter("d")
def fmt_ts(ts):
    if not ts or len(ts) < 8:
        return ""
    return f"{MO[int(ts[4:6])]} {int(ts[6:8])}, {ts[:4]}"


@app.template_filter("n")
def fmt_n(x):
    return f"{x:,}" if isinstance(x, int) else x


def surt(host, path, query=""):
    """The Wayback Machine's urlkey for an address on one of the editions."""
    host = host.lower()
    if host.startswith("www."):
        host = host[4:]
    h = ",".join(reversed(host.split(".")))
    p = (path or "/").lower()
    if len(p) > 1:
        p = p.rstrip("/")
    q = "&".join(sorted(query.lower().split("&"))) if query else ""
    return f"{h}){p}" + (f"?{q}" if q else "")


def lookup(host, path, query=""):
    k = surt(host, path, query)
    row = cdb().execute("select * from q where urlkey=? and status='done'", (k,)).fetchone()
    if not row and not query:
        # Drupal served /foo and /foo/index.html alike
        row = cdb().execute("select * from q where urlkey=? and status='done'", (k + "/index.html",)).fetchone()
    return row


ATTR = re.compile(r'''((?:href|src|action|poster|data-src)\s*=\s*)(["'])(.*?)\2''', re.I | re.S)
CSSURL = re.compile(r'''url\(\s*(["']?)([^"')]+)\1\s*\)''', re.I)
SRCSET = re.compile(r'''(srcset\s*=\s*)(["'])(.*?)\2''', re.I | re.S)


DEC_DB = os.environ.get("DEC_DB", "/opt/services/dec/data/dec.db")


def dec_code(path, query):
    """The DEC document ID in a link to USAID's document library, if DEC Rebuilt has that document.
    pdf.usaid.gov/pdf_docs/PA00ABCD.pdf, .../pnabc123.pdf, dec.usaid.gov/...?...ID=PA00ABCD"""
    m = re.search(r"/pdf_docs/([A-Za-z0-9]{5,14})\.pdf$", path or "", re.I) or \
        re.search(r"(?:^|&)(?:id|docid|ctid)=([A-Za-z]{2}[A-Za-z0-9]{3,12})(?:&|$)", query or "", re.I)
    if not m:
        return None
    code = m.group(1).lower()
    try:
        c = getattr(_local, "dec", None)
        if c is None:
            c = _local.dec = sqlite3.connect(f"file:{DEC_DB}?mode=ro", uri=True, check_same_thread=False, timeout=5)
        return code if c.execute("select 1 from docs where code=?", (code,)).fetchone() else None
    except sqlite3.Error:
        return None


def make_rewriter(ed, page_url, ts):
    host = EDITIONS[ed]["host"]
    base = request.script_root + "/" + ed

    def fix(u):
        u = u.strip()
        if not u or u.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
            return u
        absu = urllib.parse.urljoin(page_url, u)
        s = urllib.parse.urlsplit(absu)
        h = (s.hostname or "").lower()
        if h.startswith("www.") and h[4:] in HOSTS:
            h = h[4:]
        if h in HOSTS:
            out = request.script_root + "/" + HOSTS[h] + (s.path or "/")
            if s.query:
                out += "?" + s.query
            if s.fragment:
                out += "#" + s.fragment
            return out
        if h in SIBLINGS:
            return SIBLINGS[h] + (s.path or "/") + (("?" + s.query) if s.query else "")
        m = re.fullmatch(r"(?:www\.)?data\.usaid\.gov", h) and re.match(r"/(?:d|api/views)/([a-z0-9]{4}-[a-z0-9]{4})", s.path or "")
        if m:
            return f"/usaid-ddl/dataset/{m.group(1)}"
        if h in ("pdf.usaid.gov", "pdf.dec.org", "dec.usaid.gov"):
            code = dec_code(s.path, s.query)
            if code:
                return f"/dec/doc/{code.upper()}"
        if h.endswith("usaid.gov"):
            # USAID's other sites are offline too: send these links to the Wayback Machine, near the page's own date.
            return f"{WB}{ts}/{absu}"
        return absu

    def rewrite(html):
        html = ATTR.sub(lambda m: m.group(1) + m.group(2) + fix(m.group(3)) + m.group(2), html)
        html = SRCSET.sub(lambda m: m.group(1) + m.group(2) + ", ".join(
            " ".join([fix(p.strip().split(" ")[0])] + p.strip().split(" ")[1:]) for p in m.group(3).split(",") if p.strip())
            + m.group(2), html)
        html = CSSURL.sub(lambda m: "url(" + m.group(1) + fix(m.group(2)) + m.group(1) + ")", html)
        return html

    return rewrite, base


NOTICE = """<div id="wml-notice" style="all:initial;display:block;background:#1b1b1b;color:#eee;font:13px/1.45 Arial,Helvetica,sans-serif;padding:7px 14px;text-align:center;position:relative;z-index:99999">
Rebuilt by <a href="{home}" style="color:#fff;text-decoration:underline">Wayback Machine Labs</a> from the Wayback Machine's capture of
<a href="{cap}" style="color:#fff;text-decoration:underline">{url}</a> on {date}. Not a USAID website.
<a href="{search}" style="color:#fff;text-decoration:underline;margin-left:8px">Search {label}</a></div>"""


def decode(b, ctype):
    m = re.search(r"charset=([\w-]+)", ctype or "", re.I) or re.search(rb'<meta[^>]+charset=["\']?([\w-]+)', b[:3000], re.I)
    enc = m.group(1) if m else "utf-8"
    if isinstance(enc, bytes):
        enc = enc.decode("ascii", "ignore")
    try:
        return b.decode(enc, "replace")
    except LookupError:
        return b.decode("utf-8", "replace")


def serve_page(ed, row):
    b = open(os.path.join(DATA, row["path"]), "rb").read()
    html = decode(b, row["ctype"])
    ts = row["got_ts"] or row["ts"]
    rewrite, base = make_rewriter(ed, row["url"], ts)
    html = rewrite(html)
    note = NOTICE.format(home=url_for("home"), cap=f"{WB}{ts}/{row['url']}", url=escape(row["url"]), date=fmt_ts(ts),
                         search=url_for("search", ed=ed), label=EDITIONS[ed]["label"])
    html, n = re.subn(r"(<body[^>]*>)", lambda m: m.group(1) + note, html, count=1, flags=re.I)
    if not n:
        html = note + html
    html = rebuilt_strip.inject(html, HERE)  # the shared "USAID, Rebuilt" bar, above our notice
    # Analytics and other trackers on the original pages call home to services we do not run.
    html = re.sub(r"<script[^>]+(?:googletagmanager|google-analytics|dap\.digitalgov\.gov|siteimproveanalytics)[^>]*>\s*</script>",
                  "", html, flags=re.I)
    r = Response(html, mimetype="text/html")
    r.headers["Cache-Control"] = "public, max-age=3600"
    return r


_incomplete = (None, {})


def incomplete():
    """Saved files known to be incomplete, from <data>/incomplete.json: {path: {size, why, url}}."""
    global _incomplete
    f = os.path.join(DATA, "incomplete.json")
    try:
        m = os.path.getmtime(f)
    except OSError:
        return {}
    if _incomplete[0] != m:
        with open(f) as fh:
            _incomplete = (m, json.load(fh))
    return _incomplete[1]


def still_incomplete(path):
    """The record for this file, unless the file has since been replaced (its size changed)."""
    rec = incomplete().get(path)
    try:
        return rec if rec and os.path.getsize(os.path.join(DATA, path)) == rec["size"] else None
    except OSError:
        return None


def incomplete_urls():
    return {v["url"] for k, v in incomplete().items() if still_incomplete(k)}


def serve_file(row):
    p = os.path.join(DATA, row["path"])
    rec = still_incomplete(row["path"])
    if rec and not request.args.get("partial"):
        # Say the copy is incomplete before handing it over: on its own it often shows as a blank window.
        q = request.query_string.decode("latin-1")
        name = urllib.parse.unquote(urllib.parse.urlsplit(row["url"]).path.rsplit("/", 1)[-1])
        r = Response(render_template("incomplete.html", rec=rec, name=name, url=row["url"],
                                     anyway="?" + (q + "&" if q else "") + "partial=1"))
        r.headers["Cache-Control"] = "no-cache"
        r.headers["X-Robots-Tag"] = "noindex"
        return r
    ct = (row["ctype"] or "").split(";")[0].strip() or None
    ext = row["path"].rsplit(".", 1)[-1].lower()
    ct = {"pdf": "application/pdf", "css": "text/css", "js": "application/javascript", "svg": "image/svg+xml"}.get(ext, ct)
    if ct == "text/css":
        ed = HOSTS[row["host"]]
        rewrite, _ = make_rewriter(ed, row["url"], row["got_ts"] or row["ts"])
        css = CSSURL.sub(lambda m: "url(" + m.group(1) + rewrite_one(rewrite, m.group(2)) + m.group(1) + ")",
                         open(p, encoding="utf-8", errors="replace").read())
        return Response(css, mimetype="text/css", headers={"Cache-Control": "public, max-age=86400"})
    name = urllib.parse.unquote(urllib.parse.urlsplit(row["url"]).path.rsplit("/", 1)[-1]) or None
    return send_file(p, mimetype=ct, max_age=86400 * 7, download_name=name, as_attachment=False)


def rewrite_one(rewrite, u):
    out = rewrite(f'href="{u}"')
    return out[6:-1]


def counts():
    c = getattr(_local, "counts", None)
    if c is None:
        c = {}
        for host, kind, n in cdb().execute("select host, kind, count(*) from q where status='done' group by 1, 2"):
            c.setdefault(HOSTS[host], {})[kind] = n
        _local.counts = c
    return c


app.jinja_env.globals.update(EDITIONS=EDITIONS, counts=counts, SITE=SITE)
app.jinja_env.filters["unq"] = lambda p: urllib.parse.unquote(p or "").lstrip("/")


@app.route("/")
def home():
    return render_template("home.html")


@app.route("/about")
def about():
    return render_template("about.html")


def fts_query(q):
    terms = []
    for w in re.findall(r"[\w'-]+", q, re.U)[:12]:
        w = w.replace('"', "")
        terms.append(f'"{w}"*' if len(w) >= 3 else f'"{w}"')
    return " ".join(terms)


@app.route("/search")
def search():
    q = (request.args.get("q") or "").strip()
    ed = request.args.get("ed", "")
    ed = ed if ed in EDITIONS else ""
    kind = request.args.get("kind", "")
    kind = kind if kind in ("page", "pdf", "document") else ""
    page = max(1, min(100, request.args.get("page", 1, type=int) or 1))
    rows, total, ready, failed = [], 0, bool(sdb()), False
    if q and ready:
        where, args = ["doc match ?"], [fts_query(q)]
        if ed:
            where.append("ed = ?")
            args.append(ed)
        if kind:
            where.append("kind = ?")
            args.append(kind)
        w = " and ".join(where)
        try:
            total = sdb().execute(f"select count(*) from doc where {w}", args).fetchone()[0]
            rows = sdb().execute(f"select ed, kind, url, path, title, ts, snippet(doc, 1, char(1), char(2), ' … ', 24) s "
                                 f"from doc where {w} order by bm25(doc, 8.0, 1.0) limit ? offset ?",
                                 args + [PER, (page - 1) * PER]).fetchall()
        except sqlite3.OperationalError:
            # The index could not be read. Say so: "0 results" would claim there is nothing to find.
            rows, total, failed = [], 0, True
    return render_template("search.html", q=q, ed=ed, kind=kind, rows=rows, total=total, page=page, per=PER, ready=ready,
                           failed=failed, cut=incomplete_urls(),
                           snip=lambda s: Markup(str(escape(re.sub(r"\s+", " ", s))).replace("\x01", "<mark>").replace("\x02", "</mark>"))
                           ), (503 if failed else 200)


@app.route("/<ed>/", defaults={"path": ""})
@app.route("/<ed>/<path:path>")
def edition(ed, path):
    if ed not in EDITIONS:
        abort(404)
    host = EDITIONS[ed]["host"]
    raw_path = "/" + path
    query = re.sub(r"(^|&)partial=1$", "", request.query_string.decode("latin-1"))  # our own, not the original's
    # Flask hands us the decoded path; the Wayback Machine's keys keep percent-encoding (in lower case).
    row = lookup(host, raw_path, query) or \
        lookup(host, urllib.parse.quote(raw_path, safe="/:@!$&'()*+,;=-._~"), query) or \
        lookup(host, urllib.parse.unquote(raw_path), urllib.parse.unquote(query))
    is_file = bool(re.search(r"\.[A-Za-z0-9]{1,5}$", raw_path)) and not raw_path.lower().endswith((".html", ".htm", ".php"))
    if not row and query and is_file:
        row = lookup(host, urllib.parse.unquote(raw_path))  # style.css?v=abc is the same file as style.css
    if not row:
        # Not copied (a ?page=N listing, an address we skipped, or something the Wayback Machine does not hold):
        # hand over to the Wayback Machine's own copy from before the edition went offline. Files go to the raw
        # capture (id_) so stylesheets, scripts and images still work inside our pages.
        target = f"https://{host}{raw_path}" + (f"?{query}" if query else "")
        ts = FALLBACK_TS
        try:
            for p in (raw_path, urllib.parse.quote(raw_path, safe="/:@!$&'()*+,;=-._~")):
                hit = cdb().execute("select ts from inv where urlkey=? or urlkey=?",
                                    (surt(host, p, query), surt(host, p))).fetchone()
                if hit:
                    ts = hit[0]
                    break
        except sqlite3.OperationalError:
            pass
        return redirect(f"{WB}{ts}{'id_' if is_file else ''}/{target}", 302)
    if row["kind"] == "page":
        return serve_page(ed, row)
    return serve_file(row)


# ------------------------------------------------------------------ search across all USAID rebuilds
def found(q, total, results, more, capped=False):
    """What the search across all rebuilds (/usaid-rebuilt/search/) asks each one for: how many matches (capped: the
    count stopped there, the real number is higher) and the first few."""
    r = jsonify(q=q, total=total, capped=capped, more=more, results=results)
    r.headers["Cache-Control"] = "public, max-age=600"
    r.headers["X-Robots-Tag"] = "noindex"
    return r


@app.route("/search.json")
def search_json():
    q = (request.args.get("q") or "").strip()[:200]
    fq = fts_query(q)
    rows, total = [], 0
    if fq and sdb():
        try:
            # Counting every match of a common word is slow on a large index, so the count stops at 10,000.
            total = sdb().execute("select count(*) from (select 1 from doc where doc match ? limit 10000)", (fq,)).fetchone()[0]
            rows = sdb().execute("select ed, kind, url, path, title, ts from doc where doc match ? "
                                 "order by bm25(doc, 8.0, 1.0) limit 5", (fq,)).fetchall()
        except sqlite3.OperationalError:
            return jsonify(error="search could not be run"), 503
    kinds = {"pdf": "PDF", "document": "Document"}
    cut = incomplete_urls()
    res = [dict(title=r["title"] or r["url"], url=url_for("edition", ed=r["ed"], path=urllib.parse.unquote(r["path"] or "").lstrip("/")),
                note=f'{kinds.get(r["kind"], "Page")} · {EDITIONS[r["ed"]]["years"]} · captured {fmt_ts(r["ts"])}' + (' · incomplete copy' if r["url"] in cut else ''))
           for r in rows]
    return found(q, total, res, url_for("search", q=q), capped=total >= 10000)


@app.errorhandler(404)
def nf(e):
    return render_template("404.html"), 404
