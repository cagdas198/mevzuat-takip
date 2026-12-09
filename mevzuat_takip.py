#!/usr/bin/env python3
"""Resmî Gazete günlük mevzuat takipçisi.

Yalnızca Python standart kütüphanesini kullanır (kurulum gerekmez).

Komutlar:
  python mevzuat_takip.py update [--backfill N]   # günü çek, veritabanına yaz, siteyi üret
  python mevzuat_takip.py build                   # veritabanından siteyi yeniden üret
  python mevzuat_takip.py parse DOSYA.html --date YYYY-MM-DD   # ayrıştırıcıyı yerel dosyada dene
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

BASE = "https://www.resmigazete.gov.tr"
ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "mevzuat.db"
CONFIG_PATH = ROOT / "config.json"
SITE_DIR = ROOT / "site"
USER_AGENT = "Mozilla/5.0 (compatible; mevzuat-takip/1.0; +kisisel-kullanim)"
TR = dt.timezone(dt.timedelta(hours=3))

SECTIONS = {
    "YASAMA BÖLÜMÜ": "Yasama",
    "YÜRÜTME VE İDARE BÖLÜMÜ": "Yürütme ve İdare",
    "YARGI BÖLÜMÜ": "Yargı",
    "İLAN BÖLÜMÜ": "İlan",
}

# Fihrist bağlantıları: /eskiler/2026/12/20261205-1.htm, .pdf, ilanlar vb.
LINK_RE = re.compile(r"(eskiler/\d{4}/\d{2}/|ilanlar/|\.htm$|\.pdf$)", re.I)
ISSUE_RE = re.compile(r"(\d{5})\s+Sayılı", re.I)

DEFAULT_CONFIG = {
    "backfill_days_on_first_run": 30,
    "site_days": 365,
    "include_ilan": False,
    "topics": {
        "Vergi": ["vergi", "KDV", "harç", "damga", "stopaj", "muhasebe", "vergi usul"],
        "SGK ve Sigorta": ["sosyal güvenlik", "SGK", "prim", "sigorta", "emeklilik"],
        "İş Sağlığı ve Güvenliği": ["iş sağlığı", "iş güvenliği", "iş kazası", "meslek hastalığı", "İSG"],
        "Çalışma ve İstihdam": ["iş kanunu", "asgari ücret", "kıdem", "istihdam", "çalışma izni", "iş sözleşmesi"],
        "Enerji": ["enerji", "elektrik", "doğal gaz", "EPDK", "yenilenebilir", "güneş", "rüzgar", "lisans"],
        "Gümrük ve Dış Ticaret": ["gümrük", "ithalat", "ihracat", "dış ticaret", "menşe", "ek mali yükümlülük"],
        "Yatırım ve Teşvik": ["teşvik", "yatırım", "serbest bölge", "ihracat desteği", "hibe"],
        "Yapı ve İmar": ["imar", "yapı denetim", "yapı ruhsat", "iskan", "kentsel dönüşüm"],
        "Çevre": ["çevre", "atık", "emisyon", "iklim", "ÇED"],
        "Ticaret ve Şirketler": ["ticaret kanunu", "şirket", "anonim", "limited şirket", "e-ticaret", "tüketici"],
        "Kişisel Veri ve Bilişim": ["kişisel veri", "KVKK", "siber", "bilgi güvenliği", "elektronik haberleşme"],
    },
}


# --------------------------------------------------------------------------
# Yardımcılar
# --------------------------------------------------------------------------
def tr_upper(s: str) -> str:
    return s.replace("i", "İ").replace("ı", "I").upper()


def tr_lower(s: str) -> str:
    return s.replace("İ", "i").replace("I", "ı").lower()


def tr_title(s: str) -> str:
    """'TEBLİĞLER' -> 'Tebliğler' (str.title() Türkçe İ/I harflerini bozar)."""
    return " ".join(w[:1] + tr_lower(w[1:]) for w in s.split(" "))


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " ")).strip()


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        CONFIG_PATH.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")
        return json.loads(json.dumps(DEFAULT_CONFIG))
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    for k, v in DEFAULT_CONFIG.items():
        cfg.setdefault(k, v)
    return cfg


def today_tr() -> dt.date:
    return dt.datetime.now(TR).date()


# --------------------------------------------------------------------------
# Ayrıştırıcı
# --------------------------------------------------------------------------
class FihristParser(HTMLParser):
    """Sayfadaki bölüm/tür başlıklarını izler, fihrist bağlantılarını toplar."""

    def __init__(self, page_url: str):
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.items: list[dict] = []
        self.texts: list[str] = []
        self.section = ""
        self.type = ""
        self._skip = 0
        self._in_a = False
        self._href: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        elif tag == "a":
            self._in_a = True
            self._href = dict(attrs).get("href")
            self._buf = []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._in_a:
            self._in_a = False
            title = clean("".join(self._buf))
            href = self._href
            self._href = None
            if href and title and LINK_RE.search(href) and self.section:
                self.items.append(
                    {
                        "section": SECTIONS.get(self.section, tr_title(self.section)),
                        "type": tr_title(self.type) if self.type else "",
                        "title": title,
                        "url": urljoin(self.page_url, href),
                    }
                )

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_a:
            self._buf.append(data)
            return
        t = clean(data)
        if not t:
            return
        self.texts.append(t)
        head = t.rstrip(":").strip()
        if head in SECTIONS:
            self.section, self.type = head, ""
        elif self.section and self._looks_like_heading(head):
            self.type = head

    @staticmethod
    def _looks_like_heading(t: str) -> bool:
        return (
            3 <= len(t) <= 70
            and t == tr_upper(t)
            and bool(re.search(r"[A-ZÇĞİÖŞÜ]{3}", t))
            and not t.isdigit()
        )


def parse_page(html_text: str, page_url: str) -> tuple[list[dict], str]:
    p = FihristParser(page_url)
    p.feed(html_text)
    p.close()
    issue = ""
    for t in p.texts:
        m = ISSUE_RE.search(t)
        if m:
            issue = m.group(1)
            break
    seen, items = set(), []
    for it in p.items:
        key = (it["url"], it["title"])
        if key not in seen:
            seen.add(key)
            items.append(it)
    return items, issue


# --------------------------------------------------------------------------
# Konu eşleştirme
# --------------------------------------------------------------------------
def compile_topics(topics: dict[str, list[str]]):
    compiled = {}
    for name, kws in topics.items():
        pats = []
        for kw in kws:
            k = re.escape(tr_lower(kw))
            pats.append(re.compile(rf"(?<!\w){k}" if len(kw) <= 3 else k))
        compiled[name] = pats
    return compiled


def match_topics(title: str, compiled) -> list[str]:
    low = tr_lower(title)
    return [name for name, pats in compiled.items() if any(p.search(low) for p in pats)]


# --------------------------------------------------------------------------
# Veritabanı
# --------------------------------------------------------------------------
def open_db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS items(
            id TEXT PRIMARY KEY, date TEXT NOT NULL, issue TEXT, mukerrer INTEGER DEFAULT 0,
            section TEXT, type TEXT, title TEXT NOT NULL, url TEXT, topics TEXT DEFAULT '[]',
            first_seen TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_items_date ON items(date);
        CREATE TABLE IF NOT EXISTS fetched_days(date TEXT, variant TEXT, status TEXT, n INTEGER,
            PRIMARY KEY(date, variant));
        """
    )
    return con


def save_items(con, day: dt.date, issue: str, mukerrer: bool, items: list[dict], compiled) -> int:
    new = 0
    for it in items:
        iid = hashlib.sha1(f"{day}|{it['url']}|{it['title']}".encode()).hexdigest()[:16]
        topics = match_topics(it["title"], compiled)
        cur = con.execute(
            "INSERT OR IGNORE INTO items(id,date,issue,mukerrer,section,type,title,url,topics,first_seen)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (iid, day.isoformat(), issue, int(mukerrer), it["section"], it["type"], it["title"],
             it["url"], json.dumps(topics, ensure_ascii=False), today_tr().isoformat()),
        )
        new += cur.rowcount
        if not cur.rowcount:  # konu listesi değiştiyse güncelle
            con.execute("UPDATE items SET topics=? WHERE id=?", (json.dumps(topics, ensure_ascii=False), iid))
    return new


# --------------------------------------------------------------------------
# Ağ
# --------------------------------------------------------------------------
def http_get(url: str, retries: int = 3) -> str | None:
    """200 → metin, 404 → None, diğer hatalar → istisna."""
    last: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "tr"})
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                charset = r.headers.get_content_charset() or "utf-8"
                return raw.decode(charset, errors="replace")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            last = e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{url} alınamadı: {last}")


def day_url(day: dt.date, variant: str = "") -> str:
    return f"{BASE}/{day:%d.%m.%Y}{variant}"


# --------------------------------------------------------------------------
# Güncelleme akışı
# --------------------------------------------------------------------------
def update(backfill: int | None) -> int:
    cfg = load_config()
    compiled = compile_topics(cfg["topics"])
    con = open_db()
    first_run = con.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
    if backfill is None:
        backfill = cfg["backfill_days_on_first_run"] if first_run else 2

    today = today_tr()
    problems = 0
    total_new = 0
    for n in range(backfill, -1, -1):
        day = today - dt.timedelta(days=n)
        for variant in ("", "-1"):  # "-1": mükerrer sayı (varsa)
            row = con.execute(
                "SELECT status FROM fetched_days WHERE date=? AND variant=?", (day.isoformat(), variant)
            ).fetchone()
            if row and row[0] in ("ok", "none") and day < today - dt.timedelta(days=1):
                continue
            url = day_url(day, variant)
            try:
                page = http_get(url)
            except RuntimeError as e:
                print(f"! {day} {variant or 'ana'}: {e}", file=sys.stderr)
                problems += 1
                continue
            if page is None:
                status, count = "none", 0
            else:
                items, issue = parse_page(page, url)
                if not cfg["include_ilan"]:
                    items = [i for i in items if i["section"] != "İlan"]
                if items:
                    status, count = "ok", len(items)
                    added = save_items(con, day, issue, variant != "", items, compiled)
                    total_new += added
                    print(f"+ {day} {variant or 'ana'}: {count} madde ({added} yeni)")
                elif variant == "":
                    status, count = "empty", 0
                    problems += 1
                    print(f"! {day}: sayfa alındı ama madde ayrıştırılamadı (site yapısı değişmiş olabilir)",
                          file=sys.stderr)
                else:
                    status, count = "none", 0
            con.execute("INSERT OR REPLACE INTO fetched_days VALUES(?,?,?,?)",
                        (day.isoformat(), variant, status, count))
            con.commit()
            time.sleep(0.7)  # siteye nazik davran
    build_site(con, cfg)
    print(f"Bitti: {total_new} yeni madde, site: {SITE_DIR / 'index.html'}")
    return 3 if problems else 0


# --------------------------------------------------------------------------
# Site üretimi
# --------------------------------------------------------------------------
def build_site(con: sqlite3.Connection, cfg: dict) -> None:
    today = today_tr()
    since = (today - dt.timedelta(days=int(cfg["site_days"]))).isoformat()
    recent = (today - dt.timedelta(days=1)).isoformat()
    rows = con.execute(
        "SELECT date,issue,mukerrer,section,type,title,url,topics,first_seen FROM items"
        " WHERE date>=? ORDER BY date DESC, mukerrer, rowid",
        (since,),
    ).fetchall()
    items = [
        {"d": r[0], "n": r[1], "m": r[2], "s": r[3], "t": r[4], "title": r[5], "u": r[6],
         "k": json.loads(r[7]), "new": r[8] >= recent}
        for r in rows
    ]
    data = {
        "generated": dt.datetime.now(TR).strftime("%d.%m.%Y %H:%M"),
        "topics": list(cfg["topics"].keys()),
        "items": items,
    }
    SITE_DIR.mkdir(exist_ok=True)
    (SITE_DIR / "data.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    (SITE_DIR / "index.html").write_text(HTML_TEMPLATE.replace("__DATA__", payload), encoding="utf-8")

    latest_day = items[0]["d"] if items else None
    lines = [f"# Resmî Gazete özeti ({latest_day or '-'})", ""]
    for it in items:
        if it["d"] != latest_day:
            break
        tag = f" `{', '.join(it['k'])}`" if it["k"] else ""
        lines.append(f"- [{it['title']}]({it['u']}){tag}")
    (SITE_DIR / "latest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


HTML_TEMPLATE = r"""<!doctype html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mevzuat Takip</title>
<style>
:root{--bg:#f6f5f1;--card:#fff;--ink:#1d1d1b;--mute:#6b6a64;--line:#e2e0d8;--accent:#0b5c4a;--chip:#e8efec;--new:#c2410c}
@media (prefers-color-scheme:dark){:root{--bg:#161614;--card:#1f1f1c;--ink:#ecebe6;--mute:#9a988f;--line:#33322d;--accent:#5fc3a8;--chip:#26332f;--new:#fb923c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
header{padding:20px 16px 8px;max-width:980px;margin:0 auto}h1{font-size:22px;margin:0}
.sub{color:var(--mute);font-size:13px;margin-top:2px}
main{max-width:980px;margin:0 auto;padding:0 16px 48px}
.bar{position:sticky;top:0;background:var(--bg);padding:10px 0;border-bottom:1px solid var(--line);z-index:2}
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:8px}
input,select{font:inherit;color:var(--ink);background:var(--card);border:1px solid var(--line);border-radius:8px;padding:7px 10px}
input[type=search]{flex:1;min-width:200px}
.chip{border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:999px;padding:3px 11px;font-size:13px;cursor:pointer}
.chip[aria-pressed=true]{background:var(--accent);border-color:var(--accent);color:#fff}
label.t{font-size:13px;color:var(--mute);display:flex;gap:5px;align-items:center}
h2{font-size:15px;margin:22px 0 8px;color:var(--mute);font-weight:600}
.item{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin-bottom:8px}
.item a{color:var(--ink);text-decoration:none}.item a:hover{text-decoration:underline}
.meta{font-size:12px;color:var(--mute);margin-top:4px;display:flex;gap:8px;flex-wrap:wrap}
.tag{background:var(--chip);color:var(--accent);border-radius:6px;padding:0 6px}
.new{color:var(--new);font-weight:700;font-size:11px;margin-right:6px}
.empty{color:var(--mute);padding:30px 0;text-align:center}
footer{color:var(--mute);font-size:12px;margin-top:30px}
</style>
</head>
<body>
<header><h1>Mevzuat Takip</h1><div class="sub" id="sub"></div></header>
<main>
<div class="bar">
  <div class="row">
    <input id="q" type="search" placeholder="Başlıkta ara (ör. KDV, yönetmelik, enerji)…">
    <select id="type"><option value="">Tüm türler</option></select>
    <input id="from" type="date" title="Başlangıç"><input id="to" type="date" title="Bitiş">
  </div>
  <div class="row" id="chips"></div>
  <div class="row"><label class="t"><input id="watch" type="checkbox"> Yalnızca izlediğim konular</label>
  <label class="t"><input id="onlynew" type="checkbox"> Yalnızca yeniler</label><span class="sub" id="count"></span></div>
</div>
<div id="list"></div>
<footer>Başlıklar Resmî Gazete fihristinden otomatik alınır; bağlayıcı metin için bağlantıdaki resmî yayına bakın. Bu sayfa hukuki görüş değildir.</footer>
</main>
<script>
const DATA = __DATA__;
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const lc = s => s.toLocaleLowerCase('tr');
const fmt = d => { const [y,m,g] = d.split('-'); return `${g}.${m}.${y}`; };
const state = {topics: new Set()};
try { const s = JSON.parse(localStorage.getItem('mt-topics')||'[]'); s.forEach(x=>state.topics.add(x)); } catch(e){}
$('sub').textContent = `Son güncelleme: ${DATA.generated} · ${DATA.items.length} madde`;
[...new Set(DATA.items.map(i=>i.t).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'tr'))
  .forEach(t=>{const o=document.createElement('option');o.value=t;o.textContent=t;$('type').appendChild(o);});
DATA.topics.forEach(t=>{const b=document.createElement('button');b.className='chip';b.textContent=t;
  b.setAttribute('aria-pressed',state.topics.has(t));
  b.onclick=()=>{state.topics.has(t)?state.topics.delete(t):state.topics.add(t);b.setAttribute('aria-pressed',state.topics.has(t));
    try{localStorage.setItem('mt-topics',JSON.stringify([...state.topics]))}catch(e){};render();};$('chips').appendChild(b);});
function render(){
  const q = lc($('q').value.trim()), ty = $('type').value, f = $('from').value, to = $('to').value;
  const w = $('watch').checked, nw = $('onlynew').checked;
  const out = DATA.items.filter(i =>
    (!q || lc(i.title).includes(q)) && (!ty || i.t===ty) && (!f || i.d>=f) && (!to || i.d<=to) &&
    (!state.topics.size || i.k.some(k=>state.topics.has(k))) && (!w || i.k.length) && (!nw || i.new));
  $('count').textContent = `${out.length} sonuç`;
  if(!out.length){ $('list').innerHTML = '<div class="empty">Sonuç yok.</div>'; return; }
  let html = '', cur = '';
  for(const i of out.slice(0,1500)){
    if(i.d!==cur){cur=i.d;html+=`<h2>${fmt(i.d)}${i.n?` · Sayı ${esc(i.n)}`:''}</h2>`;}
    html += `<div class="item"><a href="${esc(i.u)}" target="_blank" rel="noopener">${i.new?'<span class="new">YENİ</span>':''}${esc(i.title)}</a>
      <div class="meta"><span>${esc(i.s)}${i.t?' · '+esc(i.t):''}${i.m?' · Mükerrer':''}</span>${i.k.map(k=>`<span class="tag">${esc(k)}</span>`).join('')}</div></div>`;
  }
  $('list').innerHTML = html;
}
['q','type','from','to','watch','onlynew'].forEach(id=>$(id).addEventListener('input',render));
render();
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("update")
    u.add_argument("--backfill", type=int, default=None, help="kaç gün geriye gidilecek")
    sub.add_parser("build")
    p = sub.add_parser("parse")
    p.add_argument("file")
    p.add_argument("--date", required=True)
    a = ap.parse_args(argv)

    if a.cmd == "update":
        return update(a.backfill)
    if a.cmd == "build":
        cfg = load_config()
        build_site(open_db(), cfg)
        print("Site üretildi:", SITE_DIR / "index.html")
        return 0
    if a.cmd == "parse":
        day = dt.date.fromisoformat(a.date)
        items, issue = parse_page(Path(a.file).read_text(encoding="utf-8"), day_url(day))
        print(f"Sayı: {issue or '?'} — {len(items)} madde")
        for it in items:
            print(f"[{it['section']} / {it['type']}] {it['title']}\n    {it['url']}")
        return 0 if items else 3
    return 1


if __name__ == "__main__":
    sys.exit(main())
