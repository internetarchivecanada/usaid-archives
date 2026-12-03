"""Build search.db: the text of every copied page, PDF and document, for the site's search. Resumable and incremental:
run it again as copying goes on (launchd job com.wbmstudio.usaid-archives-index loops until copying is finished).

    python3 tools/index.py run
    python3 tools/index.py status

Pages: title + the main content (Drupal's #main-content / <main>), without menus and footers.
Pages with the same main text (a page reached under a language prefix such as /fr/ that shows the same English text)
are indexed once, under the shortest address.
PDFs: pdftotext. Word files: macOS textutil. Excel/PowerPoint (xlsx/pptx): text from their XML.
"""
from urllib.parse import unquote, urlsplit
import json, hashlib, html as htmlmod, io, os, re, sqlite3, subprocess, sys, tempfile, time, zipfile
from concurrent.futures import ThreadPoolExecutor

DATA = os.environ.get("UA_DATA", "/Volumes/8tb-ext/data/usaid-archives")
BIN = "/opt/homebrew/bin"
MAXCHARS = 300_000
EDS = json.loads(os.environ.get("UA_EDS", '{"2012-2017.usaid.gov": "2012-2017", "2017-2020.usaid.gov": "2017-2020"}'))


def log(*a):
    print(time.strftime("%F %T"), *a, flush=True)


def sconn():
    c = sqlite3.connect(os.path.join(DATA, "search.db"), timeout=120)
    c.execute("pragma journal_mode=wal")
    c.execute("create virtual table if not exists doc using fts5(title, text, ed unindexed, kind unindexed, url unindexed, "
              "path unindexed, ts unindexed, tokenize='unicode61 remove_diacritics 2')")
    c.execute("create table if not exists seen (urlkey text primary key, hash text, plen int, chars int, err text, done real)")
    c.execute("create index if not exists seen_hash on seen(hash)")
    return c


def clean(t):
    t = htmlmod.unescape(t)
    t = re.sub(r"[ \t\f\v\r]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t).strip()


def page_text(b):
    s = b.decode("utf-8", "replace")
    title = re.search(r"<title[^>]*>(.*?)</title>", s, re.S | re.I)
    title = clean(re.sub(r"\s*\|\s*(?:Archive - )?U\.S\. Agency for International Development\s*$", "", title.group(1))) if title else ""
    s = re.sub(r"(?is)<(script|style|noscript|nav|header|footer)\b.*?</\1>", " ", s)
    m = re.search(r'(?is)<a id="main-content"></a>(.*)', s) or re.search(r"(?is)<main\b[^>]*>(.*?)</main>", s) or \
        re.search(r'(?is)id="main-content"[^>]*>(.*)', s) or re.search(r"(?is)<body[^>]*>(.*)", s)
    body = m.group(1) if m else s
    body = re.sub(r"(?is)<div[^>]+(?:region-footer|footer|block-menu|breadcrumb)[^>]*>.*$", " ", body)
    body = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h\d|tr)>", "\n", body)
    return title, clean(re.sub(r"<[^>]+>", " ", body))[:MAXCHARS]


def tmpfile(b, ext):
    f = tempfile.NamedTemporaryFile(suffix="." + ext, dir=os.path.join(DATA, "tmp"), delete=False)
    f.write(b)
    f.close()
    return f.name


def file_text(path, ext):
    b = open(path, "rb").read()
    if b[:4] == b"%PDF":
        r = subprocess.run([f"{BIN}/pdftotext", "-enc", "UTF-8", "-q", path, "-"], capture_output=True, timeout=300)
        return clean(r.stdout.decode("utf-8", "replace"))
    if b[:2] == b"PK":
        z = zipfile.ZipFile(io.BytesIO(b))
        names = z.namelist()
        if "word/document.xml" in names:
            ext = "docx"
        else:
            parts = [n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml|xl/sharedStrings\.xml", n)]
            return clean("\n".join(" ".join(re.findall(r"<(?:a:)?t[^>]*>([^<]*)</(?:a:)?t>", z.read(n).decode("utf-8", "replace")))
                                   for n in parts))
    if ext in ("doc", "docx", "rtf", "txt", "html", "htm") or b[:4] == b"\xd0\xcf\x11\xe0" or b[:5] == b"{\\rtf":
        t = tmpfile(b, ext if ext in ("doc", "docx", "rtf", "txt") else "doc")
        try:
            r = subprocess.run(["/usr/bin/textutil", "-convert", "txt", "-stdout", t], capture_output=True, timeout=180)
            return clean(r.stdout.decode("utf-8", "replace"))
        finally:
            os.remove(t)
    if ext in ("csv", "xml", "json"):
        return clean(b.decode("utf-8", "replace"))
    return ""


def one(row):
    urlkey, host, kind, url, path, ts = row
    full = os.path.join(DATA, path)
    out = {"urlkey": urlkey, "ed": EDS[host], "kind": kind, "url": url, "ts": ts, "title": "", "text": "", "err": None}
    try:
        if kind == "page":
            out["title"], out["text"] = page_text(open(full, "rb").read())
        else:
            out["text"] = file_text(full, path.rsplit(".", 1)[-1].lower())[:MAXCHARS]
            name = re.sub(r"[?#].*", "", url).rsplit("/", 1)[-1]
            out["title"] = re.sub(r"[_+]", " ", unquote(name)).strip()
            if kind == "pdf" and out["text"]:
                first = next((l.strip() for l in out["text"].splitlines()[:15] if len(l.strip()) > 12), "")
                if first:
                    out["title"] = f"{first[:140]} ({out['title']})"
    except Exception as e:
        out["err"] = f"{type(e).__name__}: {e}"[:200]
    return out


def req_path(url):
    s = urlsplit(url)
    return (s.path or "/") + (("?" + s.query) if s.query else "")


def batch(c, rows):
    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(one, rows))
    for o in res:
        h = hashlib.sha1((o["ed"] + "\n" + o["title"] + "\n" + o["text"]).encode()).hexdigest() if o["text"] else None
        p = req_path(o["url"])
        dup = None
        if h and o["kind"] == "page":
            dup = c.execute("select urlkey, plen from seen where hash=? and chars>0 order by plen limit 1", (h,)).fetchone()
        if dup and dup[1] <= len(p):
            c.execute("insert or replace into seen values (?,?,?,?,?,?)", (o["urlkey"], h, len(p), 0, "same text as " + dup[0], time.time()))
            continue
        if dup:  # this address is shorter: index it instead of the earlier one
            c.execute("delete from doc where url=?", (prev_url(c, dup[0]),))
            c.execute("update seen set chars=0, err=? where urlkey=?", ("same text as " + o["urlkey"], dup[0]))
        c.execute("insert or replace into seen values (?,?,?,?,?,?)", (o["urlkey"], h, len(p), len(o["text"]), o["err"], time.time()))
        if o["text"] or o["title"]:
            c.execute("insert into doc(title, text, ed, kind, url, path, ts) values (?,?,?,?,?,?,?)",
                      (o["title"], o["text"], o["ed"], o["kind"], o["url"], p, o["ts"]))
    c.commit()
    return len(res)


def prev_url(c, urlkey):
    if not attached(c):
        c.execute("attach database ? as cp", (os.path.join(DATA, "copy.db"),))
    r = c.execute("select url from cp.q where urlkey=?", (urlkey,)).fetchone()
    return r[0] if r else ""


def attached(c):
    return any(r[1] == "cp" for r in c.execute("pragma database_list"))


def todo(c, limit):
    if not attached(c):
        c.execute("attach database ? as cp", (os.path.join(DATA, "copy.db"),))
    rows = c.execute("select q.urlkey, q.host, q.kind, q.url, q.path, coalesce(q.got_ts, q.ts) from cp.q q "
                     "left join seen s on s.urlkey=q.urlkey where q.status='done' and s.urlkey is null "
                     "and q.kind in ('page','pdf','document') order by length(q.url) limit ?", (limit,)).fetchall()
    left = c.execute("select count(*) from cp.q where status='todo'").fetchone()[0]
    return rows, left


def settle(path, wait=20):
    """Leave a database as an ordinary file once this job has finished with it.

    The site opens these files read-only, as another user. A file left in write-ahead-log mode cannot be opened that
    way after the job has gone, because the -shm file it needs goes with the job, and the site then finds nothing.
    If another program still has the file open, the mode stays as it is and so do its -wal and -shm files, which
    works too."""
    if not os.path.exists(path):
        return
    try:
        c = sqlite3.connect(path, timeout=wait)
        mode = c.execute("pragma journal_mode=delete").fetchone()[0]
        c.close()
    except sqlite3.Error as e:
        mode = "unchanged (%s)" % e
    print(time.strftime("%F %T"), os.path.basename(path), "journal mode:", mode, flush=True)


def run():
    os.makedirs(os.path.join(DATA, "tmp"), exist_ok=True)
    c = sconn()
    n = 0
    while True:
        rows, left = todo(c, 600)
        if not rows:
            if left == 0:
                log("all indexed")
                c.close()
                status()
                # This job is the last one out: leave both files so the site can open them after a restart.
                settle(os.path.join(DATA, "search.db"), 90)
                settle(os.path.join(DATA, "copy.db"), 90)
                return
            time.sleep(120)
            continue
        n += batch(c, rows)
        if n % 3000 < 600:
            log("indexed", n)


def status():
    c = sconn()
    print("search rows by edition and kind:", c.execute("select ed, kind, count(*) from doc group by 1,2").fetchall())
    print("seen %s, duplicates skipped %s, empty %s, errors %s" % c.execute(
        "select count(*), sum(err like 'same text%'), sum(chars=0 and err is null), sum(err is not null and err not like 'same text%') from seen").fetchone())
    c.close()


if __name__ == "__main__":
    {"run": run, "status": status}[sys.argv[1]]()
