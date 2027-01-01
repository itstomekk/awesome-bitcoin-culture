"""Monthly discovery scan for Awesome Bitcoin Culture: who is new that the list does not have yet.

Sources (all read-only, nothing is posted or added):
  1. Timechain Art Magazine artist directory  -> artists not in README.md
  2. Bitcoin For The Arts newsletter (beehiiv) -> recent issues + outbound links not in README.md
  3. Nostr hashtags (#bitcoinart, #bitcoinartist, #artstr + bitcoin words) -> authors ranked by
     Brainstorm web of trust (NIP-85 scores relay), known accounts removed

Usage (Nostr only covers tagged posts; X needs the paid route in x_scan.py): python tools/discovery/monthly_scan.py [--days 35] [--min-rank 40] [--out report.md]
Needs nak (C:/Users/Lenovo/Hermes/tools/nak/nak.exe). Writes the report to stdout and --out.
Candidates are LEADS only: a row needs its own page that shows the work (see curated-list-maintenance).
"""
import argparse
import json
import re
import shutil
import subprocess
import time
import tempfile
import unicodedata
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
SOCIALS = ROOT / "gallery" / "data" / "socials.json"
NAK = shutil.which("nak") or r"C:\Users\Lenovo\Hermes\tools\nak\nak.exe"
BRAINSTORM = "wss://scores.brainstorm.world"
BRAINSTORM_PK = "7e2bc300606d65fd285c7eca8d7ecb1b0085d14686d6c5950531952628316c89"
RELAYS = ["wss://nos.lol", "wss://relay.primal.net", "wss://relay.damus.io", "wss://nostr.mom"]
HASHTAGS = {  # tag -> must the text also mention bitcoin words? (broad art tags are firehoses without it)
    "bitcoinart": False, "bitcoinartist": False, "timechainart": False, "bitcoinpainting": False,
    "bitcoinculture": False, "bitcoinmusic": False, "bitcoinfilm": False, "bitcoinbook": False,
    "artstr": True, "art": True, "artist": True, "nostrart": True, "painting": True, "sculpture": True,
    "illustration": True, "music": True, "musicstr": True, "photography": True, "photostr": True,
}
BTC_WORDS = re.compile(r"bitcoin|btc\b|sats\b|satoshi|₿|lightning|timechain|orange.?pill|hodl", re.I)
SKIP_HOSTS = {"x.com", "twitter.com", "youtube.com", "youtu.be", "instagram.com", "facebook.com", "linkedin.com",
              "beehiiv.com", "bitcoinforthearts.org", "timechainartmagazine.com", "github.com", "t.me",
              "primal.net", "njump.me", "nostr.band", "substack.com", "google.com", "apple.com", "spotify.com",
              "wikipedia.org", "bitcoin.org", "tiktok.com", "gettr.com", "paypal.com", "eventbrite.com",
              "wavlake.com", "gstatic.com", "googleapis.com", "nypl.org", "w3.org", "fountain.fm", "stacker.news", "amazon.com", "etsy.com", "opensea.io"}
HDR = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
BECH = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def get(url, timeout=45):
    req = urllib.request.Request(url, headers=HDR)
    return urllib.request.urlopen(req, timeout=timeout).read().decode("utf8", "replace")


def norm(s):
    s = unicodedata.normalize("NFKD", s.lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in s if not unicodedata.combining(c)))


def npub_to_hex(npub):
    if not npub.startswith("npub1"):
        return None
    data = [BECH.find(c) for c in npub[5:-6]]
    if min(data) < 0:
        return None
    acc = bits = 0
    out = []
    for v in data:
        acc = (acc << 5) | v
        bits += 5
        while bits >= 8:
            bits -= 8
            out.append((acc >> bits) & 255)
    return bytes(out).hex() if len(out) == 32 else None


def known_state():
    readme = README.read_text(encoding="utf-8")
    urls = re.findall(r"\]\((https?://[^)\s]+)\)", readme)
    hosts = {urlparse(u).netloc.lower().removeprefix("www.") for u in urls}
    slugs = {m.lower() for m in re.findall(r"timechainartmagazine\.com/artist/([^/)\s]+)", readme)}
    names = {norm(m) for m in re.findall(r"^\s*- \[([^\]]+)\]", readme, re.M)}
    soc = json.loads(SOCIALS.read_text(encoding="utf-8"))
    npubs, xs = set(), set()
    for v in soc.values():
        m = re.search(r"npub1[a-z0-9]{58}", v.get("nostr", ""))
        if m:
            h = npub_to_hex(m.group(0))
            if h:
                npubs.add(h)
        m = re.search(r"x\.com/([^/?#]+)", v.get("x", ""))
        if m:
            xs.add(m.group(1).lower())
    # parked / declined leads stay out of new reports
    declined = ""
    for f in ("waiting-room.md", "waitlist.md"):
        p = ROOT / "research" / f
        if p.exists():
            declined += p.read_text(encoding="utf-8", errors="replace").lower()
    return dict(hosts=hosts, slugs=slugs, names=names, npubs=npubs, xs=xs, declined=declined,
                readme_norm=norm(readme))


def scan_timechain(k):
    out = []
    try:
        h = get("https://timechainartmagazine.com/artist-directory/")
    except Exception as e:
        return [f"(directory fetch failed: {e})"], 0
    slugs = sorted(set(re.findall(r'href="https://timechainartmagazine\.com/artist/([^"/#?]+)', h)))
    for s in slugs:
        s0 = re.sub(r"-\d+$", "", s)
        first = norm(s0.split("-")[0])
        if s.lower() in k["slugs"] or norm(s0) in k["names"] or norm(s0) in k["readme_norm"] or (len(first) >= 7 and first in k["readme_norm"]):
            continue
        if norm(s0) in norm(k["declined"]):
            continue
        out.append(f"https://timechainartmagazine.com/artist/{s}/")
    return out, len(slugs)


def scan_bfta(k, days):
    base = "https://bitcoin-for-the-arts.beehiiv.com"
    try:
        sm = get(base + "/sitemap.xml")  # the home page is client-rendered, the sitemap lists every post
    except Exception as e:
        return [f"(newsletter fetch failed: {e})"], []
    ents = re.findall(r"<loc>https://[^<]+?(/(?:p|podcast)/[^<]+)</loc>\s*<lastmod>([0-9-]{10})</lastmod>", sm)
    ents.sort(key=lambda x: x[1], reverse=True)
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
    posts = [p for p, d in ents if d >= cutoff and "/podcast/" not in p][:20]
    latest = ents[0][1] if ents else "?"
    issues, leads = [f"(latest post on the site: {latest})"], {}
    for p in posts:
        try:
            h = get(base + p)
        except Exception:
            continue
        m = re.search(r'"datePublished":"([0-9-]{10})', h) or re.search(r'property="article:published_time" content="([0-9-]{10})', h)
        date = m.group(1) if m else ""
        t = re.search(r"<title>(.*?)</title>", h, re.S)
        issues.append(f"{date or '?'} {re.sub(r'\\s+', ' ', t.group(1)).strip() if t else p} - {base}{p}")
        heads = [re.sub(r"<[^>]+>|\s+", " ", x).strip() for x in re.findall(r"<h[23][^>]*>(.*?)</h[23]>", h, re.S)]
        heads = [x for x in heads if 3 < len(x) < 60 and not x.lower().startswith(("subscribe", "share", "read more"))]
        if heads:
            issues.append("   headings: " + " / ".join(heads[:14]))
        for u in re.findall(r'href="(https?://[^"]+)"', h):
            host = urlparse(u).netloc.lower().removeprefix("www.")
            if host in SKIP_HOSTS or any(host.endswith("." + s) for s in SKIP_HOSTS) or host in k["hosts"]:
                continue
            leads.setdefault(host, u)
        time.sleep(0.5)
    return issues, sorted(leads.values())


def nak_req(args, timeout=60):
    try:
        r = subprocess.run([NAK, "req", *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                           text=True, encoding="utf8", errors="replace")
        return [json.loads(x) for x in r.stdout.splitlines() if x.startswith("{")]
    except Exception:
        return []


def brainstorm_ranks(pks):
    ranks = {}
    pks = list(pks)
    for i in range(0, len(pks), 30):
        chunk = pks[i:i + 30]
        args = ["-k", "30382", "-a", BRAINSTORM_PK]
        for p in chunk:
            args += ["-d", p]
        # The relay demands a NIP-50 token from anonymous readers; the -a filter already limits results to our scorer.
        args += ["-l", "200", "--search", "include:spam", BRAINSTORM]
        evs = nak_req(args) or nak_req(args)
        for e in evs:
            d = next((t[1] for t in e["tags"] if t[0] == "d"), None)
            tg = {t[0]: t[1] for t in e["tags"] if len(t) > 1}
            if d:
                ranks[d] = dict(rank=int(tg.get("rank", 0)), followers=int(tg.get("followers", 0)))
    return ranks


def scan_nostr(k, days, min_rank):
    since = int(time.time()) - days * 86400
    events = {}
    for tag, need in HASHTAGS.items():
        for r in RELAYS:
            for e in nak_req(["-k", "1", "-t", f"t={tag}", "--since", str(since), "-l", "500", r]):
                if need and not BTC_WORDS.search(e.get("content", "")):
                    continue
                events[e["id"]] = e
    by = defaultdict(list)
    for e in events.values():
        by[e["pubkey"]].append(e)
    cands = {p: v for p, v in by.items() if p not in k["npubs"]}
    ranks = brainstorm_ranks(cands)
    rows = []
    seen_text = set()
    for p, v in cands.items():
        rk = ranks.get(p) or dict(rank=-1, followers=0)
        if 0 <= rk["rank"] < min_rank:
            continue
        v.sort(key=lambda e: -e["created_at"])
        texts = {re.sub(r"\W+", " ", e["content"].lower())[:80] for e in v}
        dup = bool(texts & seen_text)  # copy-paste clusters survive the rank filter: flag them
        seen_text |= texts
        imgs = sum(1 for e in v if re.search(r"\.(jpe?g|png|webp|gif)|nostr\.build|blossom", e["content"], re.I))
        rows.append(dict(pk=p, rank=rk["rank"], followers=rk["followers"], posts=len(v), imgs=imgs, dup=dup,
                         sample=re.sub(r"\s+", " ", v[0]["content"])[:140], ev=v[0]["id"]))
    # Unscored authors (outside the web of trust) were checked on 2026-12-08: all bots, adult spam, AI-agent shops. Dropped.
    unscored = sum(1 for r in rows if r["rank"] < 0)
    rows = [r for r in rows if r["rank"] >= 0]
    rows.sort(key=lambda r: (r["rank"] < 0, -r["rank"], -r["imgs"]))
    return rows, len(events), len(by), len(ranks), unscored


X_QUERIES = ['#bitcoinart', '#bitcoinartist', '#bitcoinculture', '"bitcoin art" exhibition', '"bitcoin painting"',
             '"bitcoin sculpture"', '"bitcoin documentary" new', '"bitcoin novel"', '"bitcoin album"', '"bitcoin film"']
TASKFUEL = shutil.which("taskfuel") or str(Path.home() / ".local" / "bin" / "taskfuel.exe")


def scan_x(k, days=35, min_likes=5):
    """X has no free API: ottoai search via TaskFuel prepaid balance, about $0.005 per query (20 newest posts)."""
    seen, by = {}, defaultdict(list)
    for q in X_QUERIES:
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            out = f.name
        enc = urllib.parse.quote(q + " -is:retweet lang:en")
        try:
            subprocess.run([TASKFUEL, "call", f"https://x402.ottoai.services/tweet-search?query={enc}", "--max-amount", "0.01",
                            "--output", out], stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
            data = json.loads(Path(out).read_text(encoding="utf8"))["data"]["tweets"]
        except Exception:
            data = []
        for t in data:
            seen[t["id"]] = t
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
    for t in seen.values():
        if t.get("createdAt", "9")[:10] < cutoff:
            continue
        h = t["author"].lstrip("@")
        if h.lower() in k["xs"] or norm(h) in k["readme_norm"]:
            continue
        by[h].append(t)
    rows = []
    for h, v in by.items():
        likes = max(t.get("likes", 0) for t in v)
        if likes < min_likes and len(v) < 2:
            continue
        v.sort(key=lambda t: -t.get("likes", 0))
        rows.append((likes, len(v), h, v[0]["url"], re.sub(r"\s+", " ", v[0]["text"])[:130]))
    rows.sort(reverse=True)
    return rows, len(seen)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=35)
    ap.add_argument("--min-rank", type=int, default=40)
    ap.add_argument("--out")
    ap.add_argument("--skip", default="", help="comma list: timechain,bfta,nostr")
    a = ap.parse_args()
    skip = set(a.skip.split(","))
    k = known_state()
    L = [f"🔎 ABC monthly discovery scan ({time.strftime('%Y-%m-%d')}, window {a.days} d)", ""]
    if "timechain" not in skip:
        miss, total = scan_timechain(k)
        L += [f"## 1. Timechain Art Magazine directory ({total} profiles, {len(miss)} not on the list)"] + [f"- {m}" for m in miss] + [""]
    if "bfta" not in skip:
        issues, leads = scan_bfta(k, a.days)
        L += [f"## 2. Bitcoin For The Arts newsletter ({len(issues) - 1} posts in window)"] + [f"- {i}" for i in issues]
        L += ["", f"Outbound links not on the list ({len(leads)}), leads only:"] + [f"- {u}" for u in leads] + [""]
    if "nostr" not in skip:
        rows, nev, nauth, nrank, nun = scan_nostr(k, a.days, a.min_rank)
        L += [f"## 3. Nostr hashtags ({nev} posts, {nauth} authors, {nrank} scored, rank >= {a.min_rank}, known accounts removed; {nun} unscored authors dropped)"]
        if nauth and not nrank:
            L.append("⚠️ Trust-score lookup returned nothing, so this section is broken, not empty. Check the Brainstorm relay.")
        for r in rows[:40]:
            L.append(f"- {'rank ' + str(r['rank']) if r['rank'] >= 0 else 'UNSCORED (outside web of trust)'} | {r['posts']} posts, {r['imgs']} with images{' | COPY-PASTE?' if r['dup'] else ''} | "
                     f"https://njump.me/{r['ev']} | {r['sample']}")
        L += [""]
    if "x" not in skip:
        rows, n = scan_x(k, a.days)
        L += [f"## 4. X searches ({n} posts from {len(X_QUERIES)} queries, accounts we already list removed, >= 5 likes or 2+ posts; costs about $0.05)"]
        L += [f"- @{h} | {lk} likes, {c} posts | {u} | {tx}" for lk, c, h, u, tx in rows[:30]] + [""]
    L += ["Manual (no feed): Instagram hashtags; Bitcoin Arts Park / Midwest exhibitor lists; Timechain and BFTA X timelines are covered by the X searches only when they use the tags."]
    text = "\n".join(L)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
