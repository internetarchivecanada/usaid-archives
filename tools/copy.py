"""Copy the archive editions' pages and files from the Wayback Machine, exactly as captured.

    python3 tools/copy.py seed     # queue from src/inventory.csv: pages (no ?query), PDFs, documents, media
    python3 tools/copy.py assets   # queue the images, CSS and JS that copied pages use
    python3 tools/copy.py run      # copy (resumable; launchd job com.wbmstudio.usaid-archives-copy)
    python3 tools/copy.py status

Each file is stored as raw/<host>/<first 2 hex>/<sha1 of urlkey>.<ext>, unmodified (links are rewritten only when served).
Checks on every copy:
  - gzip-compressed captures are decompressed;
  - a capture that is an HTML error page where a file was expected is rejected;
  - a PDF without its end marker (often a Common Crawl upload cut at exactly 1 MiB) is replaced by a complete capture
    of the same address when the Wayback Machine has one.
State: $UA_DATA/copy.db, table q.
"""
import base64, collections, csv, gzip, hashlib, os, re, sqlite3, sys, threading, time
import urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
DATA = os.environ.get("UA_DATA", "/Volumes/8tb-ext/data/usaid-archives")
INV = os.environ.get("UA_INV", os.path.join(ROOT, "src", "inventory.csv"))
THREADS = int(os.environ.get("UA_THREADS", "8"))
UA = "WaybackMachineLabs-USAID-archives-rebuild/1.0"
CUTOFF = os.environ.get("UA_CUTOFF", "20250305235959")
MiB = 1 << 20
lock = threading.Lock()
pause_until = 0.0


def log(*a):
    print(time.strftime("%F %T"), *a, flush=True)


def conn():
    os.makedirs(DATA, exist_ok=True)
    c = sqlite3.connect(os.path.join(DATA, "copy.db"), timeout=120)
    c.execute("pragma journal_mode=wal")
    c.execute("""create table if not exists q (urlkey text primary key, host text, kind text, url text, ts text,
        status text default 'todo', tries int default 0, path text, size int, sha1 text, got_ts text, ctype text,
        note text, err text, updated real)""")
    c.execute("create index if not exists q_status on q(status)")
    return c


def ext_for(url, kind):
    p = re.sub(r"[?#].*", "", url).rsplit("/", 1)[-1]
    e = p.rsplit(".", 1)[-1].lower() if "." in p else ""
    if kind == "page":
        return "html"
    return e if re.fullmatch(r"[a-z0-9]{1,5}", e) else "bin"


def store_path(host, urlkey, ext):
    h = hashlib.sha1(urlkey.encode()).hexdigest()
    return os.path.join("raw", host, h[:2], f"{h}.{ext}")


LANG = r"(?:ar|az|dr|es|fr|hy|id|ka|km|ky|mk|ps|pt|ro|ru|sh|sr|sw|tm|uk|vi|ne|bn|zh|ht|mn|uz|tg|kk|be|bs|hr|sq|am|so)"


def trap(path):
    """Addresses made up by crawlers following Drupal's relative links in a loop; the pages repeat other pages."""
    segs = [s for s in path.split("/") if s]
    if sum(1 for s in segs if re.fullmatch(LANG, s)) > 1:
        return "language prefix repeated"
    if any(a == b for a, b in zip(segs, segs[1:])):
        return "path segment repeated"
    if len(segs) > 4 and len(segs) != len(set(segs)):
        return "path loops"
    if re.search(r"/videos/node/\d+$", path):
        return "videos/node/N (every one is the Videos listing)"
    return None


def seed():
    c = conn()
    n = collections.Counter()
    for r in csv.DictReader(open(INV)):
        k = r["kind"]
        if k not in ("page", "pdf", "document", "media") or not r["ts"]:
            continue
        if k == "page" and "?" in r["urlkey"]:
            continue  # ?page=N listings and other query variants: served from the Wayback Machine on request
        t = trap(r["urlkey"].split(")", 1)[1]) if k == "page" else None
        c.execute("insert or ignore into q(urlkey,host,kind,url,ts,path,status,note) values (?,?,?,?,?,?,?,?)",
                  (r["urlkey"], r["host"], k, r["url"], r["ts"], store_path(r["host"], r["urlkey"], ext_for(r["url"], k)),
                   "skip" if t else "todo", t))
        n[(r["host"], k, "skip" if t else "copy")] += 1
    c.commit()
    for k, v in sorted(n.items()):
        print(k, v)


def inv():
    """Table inv: every address with a 200 capture before the cutoff, and its newest such capture. The site uses it to
    send anything we did not copy to a capture that worked (the nearest capture to a date can be a 404)."""
    c = conn()
    c.execute("create table if not exists inv (urlkey text primary key, url text, ts text, kind text)")
    c.execute("delete from inv")
    n = 0
    for r in csv.DictReader(open(INV)):
        if r["ts"]:
            c.execute("insert or replace into inv values (?,?,?,?)", (r["urlkey"], r["url"], r["ts"], r["kind"]))
            n += 1
    c.commit()
    print("inv rows", n)


def assets():
    """Queue images/CSS/JS referenced by copied pages that the inventory says the Wayback Machine holds."""
    c = conn()
    inv = {}
    for r in csv.DictReader(open(INV)):
        if r["kind"] in ("image", "css/js", "font") and r["ts"]:
            inv[r["urlkey"]] = r
    want = set()
    pages = c.execute("select host, url, path from q where kind='page' and status='done'").fetchall()
    for host, url, path in pages:
        try:
            s = open(os.path.join(DATA, path), encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        for ref in re.findall(r'(?:src|href)\s*=\s*["\']([^"\']+)["\']|url\(\s*["\']?([^"\')]+)', s):
            ref = ref[0] or ref[1]
            try:
                u = urllib.parse.urljoin(url, ref.strip())
                if urllib.parse.urlsplit(u).hostname not in (host, "www." + host):
                    continue
                want.add(urlkey(u))
            except ValueError:
                # Malformed reference, e.g. square brackets read as a bad IPv6 host ("Invalid IPv6 URL").
                # One of these crashed every run of both copy jobs for days (2026-12-03); skip it.
                continue
    q = 0
    for k in want:
        r = inv.get(k) or inv.get(k.split("?")[0])
        if r:
            c.execute("insert or ignore into q(urlkey,host,kind,url,ts,path) values (?,?,?,?,?,?)",
                      (r["urlkey"], r["host"], r["kind"], r["url"], r["ts"], store_path(r["host"], r["urlkey"], ext_for(r["url"], r["kind"]))))
            q += 1
    c.commit()
    print(len(pages), "pages scanned;", len(want), "local references;", q, "queued (held by the Wayback Machine)")


def urlkey(u):
    """Close to the CDX urlkey (SURT): host reversed, lowercased, without www and scheme."""
    s = urllib.parse.urlsplit(u)
    host = (s.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = (s.path or "/").lower()
    return ",".join(reversed(host.split("."))) + ")" + path + (("?" + s.query.lower()) if s.query else "")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


opener = urllib.request.build_opener(NoRedirect)


def fetch(ts, url):
    """(body, capture_ts, content_type). Follows Wayback redirects by hand, only within the same address."""
    global pause_until
    target = f"https://web.archive.org/web/{ts}id_/{url}"
    for hop in range(6):
        while time.time() < pause_until:
            time.sleep(1)
        req = urllib.request.Request(target, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
        try:
            r = opener.open(req, timeout=180)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 307, 308) and e.headers.get("Location"):
                loc = e.headers["Location"]
                target = loc if loc.startswith("http") else "https://web.archive.org" + loc
                continue
            if e.code == 429 or e.code >= 500:
                with lock:
                    pause_until = max(pause_until, time.time() + (60 if e.code == 429 else 15))
            raise
        body = r.read()
        cl = r.headers.get("Content-Length")
        if cl and int(cl) != len(body):
            raise IOError(f"short read {len(body)} of {cl}")
        m = re.search(r"/web/(\d{14})id_/", r.geturl() or target)
        return body, (m.group(1) if m else ts), r.headers.get("Content-Type", "")
    raise IOError("too many redirects")


def gunzip(b):
    if b[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(b)
        except Exception:
            pass
    return b


def complete_pdf(b):
    return b[:4] == b"%PDF" and b"%%EOF" in b[-4096:]


def other_captures(url, have_ts):
    """Other 200 captures of this address up to the cutoff: most-captured version first, then newest."""
    u = re.sub(r"^https?://", "", url)
    q = urllib.parse.urlencode({"url": u, "fl": "timestamp,mimetype,digest", "filter": "statuscode:200", "to": CUTOFF[:14]})
    req = urllib.request.Request("https://web.archive.org/cdx/search/cdx?" + q, headers={"User-Agent": UA})
    rows = [l.split() for l in urllib.request.urlopen(req, timeout=120).read().decode().splitlines() if l.strip()]
    rows = [r for r in rows if len(r) == 3 and r[0] != have_ts and "html" not in r[1]]
    n = collections.Counter(r[2] for r in rows)
    best = {}
    for r in sorted(rows, key=lambda r: r[0], reverse=True):
        best.setdefault(r[2], r)
    return [r[0] for r in sorted(best.values(), key=lambda r: (-n[r[2]], -int(r[0])))]


def looks_html(b):
    h = b[:600].lstrip().lower()
    return h.startswith((b"<!doctype html", b"<html")) or b"<head" in h[:300]


def one(row):
    urlkey_, kind, url, ts, path = row
    c = conn()
    note = None
    try:
        body, got, ctype = fetch(ts, url)
        body = gunzip(body)
        if kind != "page" and looks_html(body):
            raise IOError("got an HTML page")
        if kind == "pdf" and not complete_pdf(body):
            note = f"capture {got} incomplete ({len(body)} bytes)"
            for alt in other_captures(url, got)[:5]:
                try:
                    b2, g2, ct2 = fetch(alt, url)
                except Exception:
                    continue
                b2 = gunzip(b2)
                if complete_pdf(b2):
                    body, got, ctype = b2, g2, ct2
                    note += f"; used complete capture {g2}"
                    break
            else:
                note += "; no complete capture found, kept it"
        full = os.path.join(DATA, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full + ".part", "wb") as f:
            f.write(body)
        os.replace(full + ".part", full)
        c.execute("update q set status='done', size=?, sha1=?, got_ts=?, ctype=?, note=?, err=null, updated=? where urlkey=?",
                  (len(body), hashlib.sha1(body).hexdigest(), got, ctype[:100], note, time.time(), urlkey_))
    except Exception as e:
        err = f"{type(e).__name__}: {e}"[:300]
        final = isinstance(e, urllib.error.HTTPError) and e.code in (403, 404, 410)
        c.execute("update q set tries=tries+1, err=?, updated=?, status=case when ? or tries+1>=5 then 'failed' else 'todo' end "
                  "where urlkey=?", (err, time.time(), 1 if final else 0, urlkey_))
    c.commit()
    c.close()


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
    c = conn()
    last = 0
    while True:
        rows = c.execute("select urlkey,kind,url,ts,path from q where status='todo' order by tries, "
                         "case kind when 'page' then 0 when 'pdf' then 1 else 2 end, random() limit 800").fetchall()
        if not rows:
            # Once the pages are in, queue the images, stylesheets and scripts they use (once), then carry on.
            c.execute("create table if not exists meta (k text primary key, v text)")
            if not c.execute("select 1 from meta where k='assets_queued'").fetchone():
                log("pages and files done; queueing the images, CSS and JS they use")
                assets()
                c.execute("insert into meta values ('assets_queued', ?)", (time.strftime("%F %T"),))
                c.commit()
                continue
            log("queue empty; done")
            status(c)
            c.close()
            settle(os.path.join(DATA, "copy.db"))
            return
        with ThreadPoolExecutor(THREADS) as ex:
            list(ex.map(one, rows))
        if time.time() - last > 300:
            status(c)
            last = time.time()


def status(c=None):
    c = c or conn()
    for host, kind, st, n, b in c.execute("select host, kind, status, count(*), coalesce(sum(size),0) from q group by 1,2,3 order by 1,2,3"):
        print(f"  {host:22} {kind:9} {st:7} {n:8,} {b / 1e9:7.2f} GB")
    h = c.execute("select count(*) from q where status='done' and updated > ?", (time.time() - 3600,)).fetchone()[0]
    fixed = c.execute("select count(*) from q where note like '%used complete capture%'").fetchone()[0]
    kept = c.execute("select count(*) from q where note like '%no complete capture%'").fetchone()[0]
    log(f"{h:,}/h last hour; PDFs swapped to a complete capture {fixed}, still incomplete {kept}")


if __name__ == "__main__":
    {"seed": seed, "inv": inv, "assets": assets, "run": run, "status": status}[sys.argv[1]]()
