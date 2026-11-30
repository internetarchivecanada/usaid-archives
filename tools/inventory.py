"""Turn the Wayback Machine capture lists (src/cdx_<host>.txt) into one row per address.

For each address (CDX urlkey, so http/https and case variants of the host collapse together) it keeps:
  the newest 200 capture (the version we copy), the first and last 200 captures, how many 200 captures there are,
  the first time it answered 404/410 after its last 200, and a rough kind (page, pdf, image, css/js, document, other).

    python3 tools/inventory.py         -> src/inventory.csv, and a summary on stdout
"""
import collections, csv, glob, os, re, sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SRC = os.path.join(ROOT, "src")
MiB = 1 << 20
# Both editions answered 404 from early March 2025 (homepage: 200 on 2025-02-21, 404 on 2025-03-06).
CUTOFF = "20250305999999"

DOC_EXT = {"doc", "docx", "xls", "xlsx", "ppt", "pptx", "csv", "zip", "txt", "rtf", "xml", "json"}
IMG_EXT = {"jpg", "jpeg", "png", "gif", "svg", "webp", "ico", "bmp", "tif", "tiff"}


def kind(url, mime):
    path = re.sub(r"[?#].*", "", url).lower()
    ext = path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else ""
    if ext == "pdf" or mime == "application/pdf":
        return "pdf"
    if ext in IMG_EXT or mime.startswith("image/"):
        return "image"
    if ext in ("css", "js") or mime in ("text/css", "application/javascript", "text/javascript"):
        return "css/js"
    if ext in ("woff", "woff2", "ttf", "eot", "otf"):
        return "font"
    if ext in DOC_EXT:
        return "document"
    if ext in ("mp4", "mp3", "mov", "wmv", "flv", "m4v", "wav"):
        return "media"
    if mime.startswith("text/html") or ext in ("", "html", "htm", "php", "aspx", "cfm"):
        return "page"
    return "other"


def main():
    rows = {}
    for f in sorted(glob.glob(os.path.join(SRC, "cdx_*.txt"))):
        host = os.path.basename(f)[4:-4]
        for line in open(f, encoding="utf-8", errors="replace"):
            p = line.split(" ")
            if len(p) != 7:
                continue
            key, ts, orig, mime, status, digest, length = p
            length = length.strip()
            r = rows.setdefault(key, {"host": host, "urlkey": key, "n200": 0, "ts": "", "url": "", "mime": "", "digest": "",
                                      "first200": "", "last200": "", "statuses": collections.Counter(), "gone": "",
                                      "redirect_ts": "", "trunc": 0})
            r["statuses"][status] += 1
            if status == "200":
                r["n200"] += 1
                r["first200"] = min(r["first200"] or ts, ts)
                if ts > r["last200"]:
                    r["last200"] = ts
                # Newest capture here; whether a file is complete (not cut at 1 MiB) is checked when copying.
                if r["ts"] < ts <= CUTOFF:
                    r.update(ts=ts, url=orig, mime=mime, digest=digest)
            elif status in ("301", "302") and ts > r["redirect_ts"]:
                r["redirect_ts"] = ts
    # first 404/410 after the last 200
    for f in sorted(glob.glob(os.path.join(SRC, "cdx_*.txt"))):
        for line in open(f, encoding="utf-8", errors="replace"):
            p = line.split(" ")
            if len(p) != 7 or p[4] not in ("404", "410"):
                continue
            r = rows.get(p[0])
            if r and r["last200"] and p[1] > r["last200"] and (not r["gone"] or p[1] < r["gone"]):
                r["gone"] = p[1]
    out = os.path.join(SRC, "inventory.csv")
    cols = ["host", "kind", "urlkey", "url", "ts", "mime", "digest", "n200", "first200", "last200", "gone", "redirect_ts", "statuses"]
    summary = collections.Counter()
    gone_month = collections.Counter()
    with open(out, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in rows.values():
            k = kind(r["url"] or r["urlkey"], r["mime"]) if r["n200"] else "never 200"
            r["kind"] = k
            summary[(r["host"], k)] += 1
            if r["gone"] and k == "page":
                gone_month[(r["host"], r["gone"][:6])] += 1
            w.writerow([r["host"], k, r["urlkey"], r["url"], r["ts"], r["mime"], r["digest"], r["n200"], r["first200"],
                        r["last200"], r["gone"], r["redirect_ts"], " ".join(f"{s}:{n}" for s, n in r["statuses"].most_common())])
    for host in sorted({h for h, _ in summary}):
        print(host)
        for (h, k), n in sorted(summary.items(), key=lambda x: -x[1]):
            if h == host:
                print(f"   {k:10} {n:8,}")
        print("   pages first seen gone (404/410 after last 200), by month:",
              sorted(((m, n) for (h, m), n in gone_month.items() if h == host), key=lambda x: -x[1])[:6])


if __name__ == "__main__":
    main()
