#!/usr/bin/env python3
"""Developer Universe: renders the GitHub profile README and its SVG cards.

Usage
  python profile/render.py                 # live data via GITHUB_TOKEN (GitHub Actions)
  python profile/render.py --data FILE     # render from a saved data JSON (offline)
  STATIC=1 python profile/render.py        # final animation frames, no motion

Edit profile/config.json, never the generated files. Nothing is invented: a value
that cannot be fetched or is not configured renders as "-" or is left out.
Generated SVGs use inline CSS animations and SMIL only (no JavaScript), so they
work inside GitHub's image sandbox. Fonts are embedded as per-card WOFF2 subsets.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import html
import io
import json
import math
import os
import random
import re
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
CARDS = ROOT / "cards"
FONT_CACHE = ROOT / ".fonts"
STATIC = os.environ.get("STATIC") == "1"
TODAY = (dt.date.fromisoformat(os.environ["RENDER_DATE"]) if os.environ.get("RENDER_DATE")
         else dt.datetime.now(dt.timezone.utc).date())
UA = "developer-universe-profile/1.0 (+https://github.com)"

# ----------------------------------------------------------------- palette
BG = "#080D1B"
LIME = "#C6FF5E"
ICE = "#78D7FF"
LAV = "#B6A0FF"
SIL = "#DCE3F0"
MUTED = "#8793AD"
DIM = "#56627E"
CHIP = "#EEF2F8"
W = 1200
MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def esc(s) -> str:
    return html.escape(str(s), quote=True)


def n(x) -> str:
    """Compact number for attributes (reproducible, no float noise)."""
    if isinstance(x, int):
        return str(x)
    s = f"{x:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def hexrgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def rgbhex(r, g, b):
    return "#%02X%02X%02X" % (round(r), round(g), round(b))


def mix(a, b, t):
    (r1, g1, b1), (r2, g2, b2) = hexrgb(a), hexrgb(b)
    return rgbhex(r1 + (r2 - r1) * t, g1 + (g2 - g1) * t, b1 + (b2 - b1) * t)


def fmt(v) -> str:
    return "—" if v is None else f"{v:,}"


def parse_date(s):
    if not s:
        return None
    return dt.date.fromisoformat(str(s)[:10])


def http(url, data=None, headers=None, timeout=25):
    h = {"User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(), r.headers.get("Content-Type", "")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print(f"  ! {url[:70]}: {e}", file=sys.stderr)
        return None, ""


# ----------------------------------------------------------------- fonts
FAMILIES = {
    "display": {"name": "Space Grotesk", "file": "SpaceGrotesk[wght].ttf",
                "url": "https://raw.githubusercontent.com/google/fonts/main/ofl/spacegrotesk/SpaceGrotesk%5Bwght%5D.ttf",
                "fallback": ["/usr/share/fonts/truetype/google-fonts/ofl/dmsans/DMSans[opsz,wght].ttf"]},
    "body": {"name": "Sora", "file": "Sora[wght].ttf",
             "url": "https://raw.githubusercontent.com/google/fonts/main/ofl/sora/Sora%5Bwght%5D.ttf",
             "fallback": ["/usr/share/fonts/truetype/google-fonts/ofl/dmsans/DMSans[opsz,wght].ttf"]},
    "mono": {"name": "JetBrains Mono", "file": "JetBrainsMono[wght].ttf",
             "url": "https://raw.githubusercontent.com/google/fonts/main/ofl/jetbrainsmono/JetBrainsMono%5Bwght%5D.ttf",
             "fallback": ["/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf|400",
                          "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf|700"]},
}
FACES = {  # css class -> (family, weight, embedded family name, css stack)
    "disp": ("display", 700, "DUDisp", "'Space Grotesk',ui-sans-serif,system-ui,sans-serif"),
    "body": ("body", 400, "DUBody", "Sora,ui-sans-serif,system-ui,sans-serif"),
    "bodyb": ("body", 600, "DUBodyB", "Sora,ui-sans-serif,system-ui,sans-serif"),
    "mono": ("mono", 400, "DUMono", "'JetBrains Mono',ui-monospace,monospace"),
    "monob": ("mono", 700, "DUMonoB", "'JetBrains Mono',ui-monospace,monospace"),
}


class Face:
    def __init__(self, key):
        self.key = key
        fam, self.weight, self.css_name, self.stack = FACES[key]
        self.family = fam
        self.font = None
        self.source = None
        try:
            self._load()
        except Exception as e:  # pragma: no cover - fallback path
            print(f"  ! font {key}: {e}", file=sys.stderr)
            self.font = None
        if self.font is not None:
            self.upm = self.font["head"].unitsPerEm
            self.cmap = self.font.getBestCmap()
            self.hmtx = self.font["hmtx"].metrics

    def _candidates(self):
        spec = FAMILIES[self.family]
        cached = FONT_CACHE / spec["file"]
        if not cached.exists() and os.environ.get("NO_FONT_DOWNLOAD") != "1":
            data, _ = http(spec["url"], timeout=40)
            if data and data[:4] in (b"\x00\x01\x00\x00", b"true", b"OTTO"):
                FONT_CACHE.mkdir(parents=True, exist_ok=True)
                cached.write_bytes(data)
        if cached.exists():
            yield str(cached), None
        for fb in spec["fallback"]:
            path, _, wt = fb.partition("|")
            if wt and int(wt) != self.weight:
                continue
            if Path(path).exists():
                yield path, None

    def _load(self):
        from fontTools.ttLib import TTFont
        for path, _ in self._candidates():
            f = TTFont(path, recalcTimestamp=False)
            if "fvar" in f:
                from fontTools.varLib import instancer
                limits = {}
                for ax in f["fvar"].axes:
                    if ax.axisTag == "wght":
                        limits["wght"] = max(ax.minValue, min(ax.maxValue, self.weight))
                    else:
                        limits[ax.axisTag] = ax.defaultValue
                f = instancer.instantiateVariableFont(f, limits)
            buf = io.BytesIO()
            f.save(buf)
            buf.seek(0)
            self.font = TTFont(buf, recalcTimestamp=False)
            self.source = Path(path).name
            return

    def width(self, text, size, ls=0.0):
        if self.font is None:
            em = 0.6 if self.family == "mono" else 0.56
            return len(text) * size * em + ls * max(0, len(text) - 1)
        total = 0
        for ch in text:
            g = self.cmap.get(ord(ch))
            adv = self.hmtx[g][0] if g in self.hmtx else self.upm * 0.6
            total += adv
        return total * size / self.upm + ls * max(0, len(text) - 1)

    def data_uri(self, chars):
        if self.font is None or not chars:
            return None
        from fontTools import subset
        opts = subset.Options()
        opts.layout_features = ["kern"]
        opts.hinting = False
        opts.desubroutinize = True
        opts.name_IDs = [1, 2]
        opts.notdef_outline = True
        opts.drop_tables += ["FFTM"]
        try:
            import brotli  # noqa: F401
            opts.flavor, mime = "woff2", "font/woff2"
        except ImportError:  # local runs without brotli still work
            opts.flavor, mime = "woff", "font/woff"
        buf = io.BytesIO()
        self.font.save(buf)
        buf.seek(0)
        from fontTools.ttLib import TTFont
        f = TTFont(buf, recalcTimestamp=False)
        sub = subset.Subsetter(opts)
        sub.populate(text="".join(sorted(set(chars) | {" "})))
        sub.subset(f)
        f.flavor = opts.flavor
        out = io.BytesIO()
        f.save(out)
        return f"data:{mime};base64," + base64.b64encode(out.getvalue()).decode()


FONTS: dict[str, Face] = {}


def face(key) -> Face:
    if key not in FONTS:
        FONTS[key] = Face(key)
    return FONTS[key]


def tw(key, text, size, ls=0.0):
    return face(key).width(str(text), size, ls)


def fit(key, text, size, maxw, ls=0.0, floor=8):
    while size > floor and tw(key, text, size, ls) > maxw:
        size -= 0.5
    return size


def wrap(key, text, size, maxw, max_lines=99):
    words, lines, cur = str(text).split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if tw(key, trial, size) <= maxw or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and tw(key, last + "…", size) > maxw:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        lines[-1] = last.rstrip(",.;:") + "…"
    return lines


# ----------------------------------------------------------------- icons
ICONS = json.loads((ROOT / "icons.json").read_text(encoding="utf-8"))


def brand(key):
    return ICONS["brands"].get(key)


def logo(key, cx, cy, size, color=None):
    ic = brand(key)
    if not ic:
        return ""
    s = size / 24
    return (f'<path d="{ic["d"]}" fill="{color or ic["hex"]}" '
            f'transform="translate({n(cx - size / 2)} {n(cy - size / 2)}) scale({n(s)})"/>')


def custom_icon(key, cx, cy, size, color, sw=1.6):
    ic = ICONS["custom"][key]
    s = size / 24
    return (f'<path d="{ic["d"]}" fill="none" stroke="{color}" stroke-width="{n(sw / s)}" '
            f'stroke-linecap="round" stroke-linejoin="round" '
            f'transform="translate({n(cx - size / 2)} {n(cy - size / 2)}) scale({n(s)})"/>')


def token(key, cx, cy, r=13, ring=None):
    """Brand logo on a light disc so every original brand colour stays visible."""
    ring_s = f' stroke="{ring}" stroke-opacity=".55" stroke-width="1"' if ring else ""
    return f'<circle cx="{n(cx)}" cy="{n(cy)}" r="{n(r)}" fill="{CHIP}"{ring_s}/>' + logo(key, cx, cy, r * 1.15)


# ----------------------------------------------------------------- svg card
BASE_CSS = """
.st{display:none}
.fb{transform-box:fill-box;transform-origin:center}
.rv{animation:rv .9s cubic-bezier(.2,.7,.2,1) backwards}
.fd{animation:fd 1s ease-out backwards}
.spin{animation:spin 60s linear infinite}
.spinr{animation:spinr 60s linear infinite}
.bob{animation:bob 6s ease-in-out infinite}
.blink{animation:blink 1.1s steps(1) infinite}
.pulse{animation:pulse 2.4s ease-in-out infinite}
.draw{animation:draw 2.2s cubic-bezier(.4,0,.2,1) backwards}
.sweep{animation:sweep 9s linear infinite}
@keyframes rv{from{opacity:0;transform:translateY(18px)}}
@keyframes fd{from{opacity:0}}
@keyframes spin{to{transform:rotate(360deg)}}
@keyframes spinr{to{transform:rotate(-360deg)}}
@keyframes bob{50%{transform:translateY(-6px)}}
@keyframes blink{50%{opacity:0}}
@keyframes pulse{50%{opacity:.25}}
@keyframes draw{from{stroke-dasharray:100;stroke-dashoffset:100}to{stroke-dasharray:100;stroke-dashoffset:0}}
@keyframes sweep{to{stroke-dashoffset:-100}}
@keyframes roll{from{transform:translateY(0)}}
@keyframes grow{from{transform:scaleX(0)}}
@media (prefers-reduced-motion:reduce){*{animation:none!important}.mo{display:none}.st{display:inline}}
"""


class Card:
    def __init__(self, name, h, title, desc):
        self.name, self.w, self.h = name, W, h
        self.title, self.desc = title, desc
        self.body, self.defs, self.css = [], [], []
        self.used = defaultdict(set)
        self.k = 0

    def uid(self, p="u"):
        self.k += 1
        return f"{p}{self.k}"

    def add(self, *parts):
        self.body.extend(p for p in parts if p)

    def t(self, x, y, s, f="body", size=14, fill=SIL, anchor=None, op=None, ls=None,
          cls=None, style=None, extra=""):
        s = str(s)
        self.used[f].update(s)
        a = [f'x="{n(x)}"', f'y="{n(y)}"', f'class="{f}{" " + cls if cls else ""}"',
             f'font-size="{n(size)}"', f'fill="{fill}"']
        if anchor:
            a.append(f'text-anchor="{anchor}"')
        if op is not None:
            a.append(f'fill-opacity="{n(op)}"')
        if ls:
            a.append(f'letter-spacing="{n(ls)}"')
        if style:
            a.append(f'style="{style}"')
        if extra:
            a.append(extra)
        return f'<text {" ".join(a)}>{esc(s)}</text>'

    def svg(self):
        faces = []
        for key in sorted(self.used):
            fc = face(key)
            uri = fc.data_uri(self.used[key])
            if uri:
                faces.append(f"@font-face{{font-family:{fc.css_name};src:url({uri});"
                             f"font-weight:{fc.weight};font-style:normal}}")
        cls = "".join(f".{k}{{font-family:{FACES[k][2]},{FACES[k][3]};font-weight:{FACES[k][1]}}}"
                      for k in sorted(self.used))
        css = "".join(faces) + cls + BASE_CSS + "".join(self.css)
        if STATIC:
            css += "*{animation:none!important}.mo{display:none}.st{display:inline}"
        css = re.sub(r"\s*\n\s*", "", css)
        body = "".join(self.body)
        if STATIC:
            body = re.sub(r"<animateMotion\b[^>]*/>|<animateMotion\b.*?</animateMotion>", "", body, flags=re.S)
            body = re.sub(r"<animate(Transform)?\b[^>]*/>", "", body)
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
                f'viewBox="0 0 {self.w} {self.h}" role="img" aria-labelledby="t d" fill="none">'
                f'<title id="t">{esc(self.title)}</title><desc id="d">{esc(self.desc)}</desc>'
                f'<defs><style>{css}</style>{"".join(self.defs)}</defs>{body}</svg>\n')


def frame(c: Card, glows=()):
    """Midnight panel, architectural grid, ambient light, luminous top edge."""
    w, h = c.w, c.h
    c.defs.append(f'<clipPath id="cc"><rect width="{w}" height="{h}" rx="26"/></clipPath>'
                  f'<pattern id="grid" width="40" height="40" patternUnits="userSpaceOnUse">'
                  f'<path d="M40 0H0V40" stroke="{SIL}" stroke-opacity=".045" stroke-width="1"/></pattern>'
                  f'<pattern id="grid2" width="200" height="200" patternUnits="userSpaceOnUse">'
                  f'<path d="M200 0H0V200" stroke="{SIL}" stroke-opacity=".06" stroke-width="1"/></pattern>'
                  f'<linearGradient id="edge" x1="0" x2="1"><stop offset="0" stop-color="{LIME}" stop-opacity="0"/>'
                  f'<stop offset=".3" stop-color="{LIME}" stop-opacity=".55"/><stop offset=".7" stop-color="{ICE}" stop-opacity=".45"/>'
                  f'<stop offset="1" stop-color="{ICE}" stop-opacity="0"/></linearGradient>')
    g = []
    for i, (x, y, r, col, op) in enumerate(glows):
        gid = f"glow{i}"
        c.defs.append(f'<radialGradient id="{gid}"><stop offset="0" stop-color="{col}" stop-opacity="{op}"/>'
                      f'<stop offset="1" stop-color="{col}" stop-opacity="0"/></radialGradient>')
        g.append(f'<circle cx="{x}" cy="{y}" r="{r}" fill="url(#{gid})"/>')
    marks = []
    for (x, y, sx, sy) in ((18, 18, 1, 1), (w - 18, 18, -1, 1), (18, h - 18, 1, -1), (w - 18, h - 18, -1, -1)):
        marks.append(f'<path d="M{x} {y + 14 * sy}V{y}H{x + 14 * sx}" stroke="{SIL}" stroke-opacity=".28"/>')
    c.add(f'<rect width="{w}" height="{h}" rx="26" fill="{BG}"/>',
          f'<g clip-path="url(#cc)"><rect width="{w}" height="{h}" fill="url(#grid)"/>'
          f'<rect width="{w}" height="{h}" fill="url(#grid2)"/>{"".join(g)}</g>',
          f'<rect x=".5" y=".5" width="{w - 1}" height="{h - 1}" rx="25.5" stroke="{SIL}" stroke-opacity=".1"/>',
          f'<path d="M90 .75H{w - 90}" stroke="url(#edge)" stroke-width="1.5"/>', "".join(marks))


def header(c: Card, idx, kicker, title, right=None, y=62):
    c.add(c.t(56, y, idx, "monob", 12, LIME, ls=1, cls="fd"))
    kx = 56 + tw("monob", idx, 12, 1) + 14
    c.add(c.t(kx, y, kicker, "mono", 11, SIL, op=.55, ls=2.2, cls="fd"))
    lx = kx + tw("mono", kicker, 11, 2.2) + 18
    rx = c.w - 56
    if right:
        rx -= tw("mono", right, 10.5, .5) + 18
        c.add(c.t(c.w - 56, y, right, "mono", 10.5, MUTED, anchor="end", ls=.5, cls="fd"))
    c.add(f'<path d="M{n(lx)} {y - 4}H{n(rx)}" stroke="{SIL}" stroke-opacity=".14"/>'
          f'<path d="M{n(rx)} {y - 8}v8" stroke="{LIME}" stroke-opacity=".6"/>')
    c.add(c.t(56, y + 50, title, "disp", 34, SIL, ls=-.5, cls="rv", style="animation-delay:.1s"))


def odometer(c: Card, x, y, value, f="disp", size=40, fill=SIL, anchor="start", delay=0.2, ls=0.0):
    """Rolling-digit counter. Final digits are the base state, so STATIC and
    reduced-motion renders show the real number with no animation."""
    s = value if isinstance(value, str) else fmt(value)
    total = tw(f, s, size, ls)
    x0 = x - total if anchor == "end" else x - total / 2 if anchor == "middle" else x
    lh = size * 1.18
    cid = c.uid("oc")
    c.defs.append(f'<clipPath id="{cid}"><rect x="{n(x0 - 2)}" y="{n(y - size * 0.95)}" '
                  f'width="{n(total + 4)}" height="{n(size * 1.24)}"/></clipPath>')
    out, cx = [f'<g clip-path="url(#{cid})">'], x0
    for i, ch in enumerate(s):
        wch = tw(f, ch, size)
        if ch.isdigit():
            d = int(ch)
            col = "".join(c.t(cx, y + k * lh, str(k), f, size, fill) for k in range(d + 1))
            out.append(f'<g transform="translate(0 {n(-d * lh)})" '
                       f'style="animation:roll {1.4 + i * .12:.2f}s cubic-bezier(.2,.8,.2,1) {delay:.2f}s backwards">{col}</g>')
        else:
            out.append(c.t(cx, y, ch, f, size, fill))
        cx += wch + ls
    out.append("</g>")
    return "".join(out)


def glass(x, y, w, h, r=16, op=.035, stroke_op=.12):
    return (f'<rect x="{n(x)}" y="{n(y)}" width="{n(w)}" height="{n(h)}" rx="{r}" fill="{SIL}" fill-opacity="{op}" '
            f'stroke="{SIL}" stroke-opacity="{stroke_op}"/>'
            f'<path d="M{n(x + r)} {n(y + .5)}H{n(x + w - r)}" stroke="{SIL}" stroke-opacity=".22"/>')


def border_sweep(x, y, w, h, r, color=LIME, dur=9, delay=0.0, seg=7):
    return (f'<rect x="{n(x)}" y="{n(y)}" width="{n(w)}" height="{n(h)}" rx="{r}" pathLength="100" '
            f'stroke="{color}" stroke-opacity=".75" stroke-width="1.4" stroke-dasharray="{seg} {100 - seg}" '
            f'stroke-linecap="round" class="sweep" style="animation-duration:{dur}s;animation-delay:{-delay:.2f}s"/>')


# ----------------------------------------------------------------- data
def empty_data(login):
    return {"login": login, "name": None, "created_at": None, "avatar_url": None, "followers": None,
            "following": None, "repo_count": None, "stars": None, "commits": None, "prs": None,
            "issues": None, "calendar": None, "years": [], "languages": [], "repos": [],
            "achievements": None, "source": "none"}


def gql(token, query, variables):
    body = json.dumps({"query": query, "variables": variables}).encode()
    raw, _ = http("https://api.github.com/graphql", data=body,
                  headers={"Authorization": f"bearer {token}", "Content-Type": "application/json"})
    if not raw:
        raise RuntimeError("GitHub GraphQL request failed")
    out = json.loads(raw)
    if out.get("errors"):
        raise RuntimeError(f"GraphQL errors: {out['errors']}")
    return out["data"]


LEVELS = {"NONE": 0, "FIRST_QUARTILE": 1, "SECOND_QUARTILE": 2, "THIRD_QUARTILE": 3, "FOURTH_QUARTILE": 4}


def fetch_github(login, token):
    q = """query($login:String!){user(login:$login){login name avatarUrl(size:240) createdAt
 followers{totalCount} following{totalCount} pullRequests{totalCount} issues{totalCount}
 publicRepos:repositories(ownerAffiliations:OWNER,privacy:PUBLIC){totalCount}
 repositories(ownerAffiliations:OWNER,privacy:PUBLIC,isFork:false,first:100,orderBy:{field:PUSHED_AT,direction:DESC}){
  nodes{name url homepageUrl description createdAt pushedAt stargazerCount
   languages(first:10,orderBy:{field:SIZE,direction:DESC}){edges{size node{name color}}}}}
 contributionsCollection{contributionYears contributionCalendar{totalContributions
  weeks{contributionDays{date contributionCount contributionLevel}}}}}}"""
    u = gql(token, q, {"login": login})["user"]
    if not u:
        raise RuntimeError(f"user {login} not found")
    cc = u["contributionsCollection"]
    years = sorted(cc["contributionYears"])
    parts = " ".join(
        f'y{y}:contributionsCollection(from:"{y}-01-01T00:00:00Z",to:"{y}-12-31T23:59:59Z")'
        f'{{totalCommitContributions contributionCalendar{{totalContributions}}}}' for y in years)
    yd = gql(token, f"query($login:String!){{user(login:$login){{{parts}}}}}", {"login": login})["user"] if years else {}
    langs = defaultdict(lambda: [0, None])
    repos = []
    for r in u["repositories"]["nodes"]:
        for e in r["languages"]["edges"]:
            langs[e["node"]["name"]][0] += e["size"]
            langs[e["node"]["name"]][1] = e["node"]["color"]
        repos.append({"name": r["name"], "url": r["url"], "homepage": r["homepageUrl"] or None,
                      "description": r["description"], "created_at": r["createdAt"],
                      "pushed_at": r["pushedAt"], "stars": r["stargazerCount"]})
    days = [{"date": d["date"], "count": d["contributionCount"], "level": LEVELS.get(d["contributionLevel"], 0)}
            for wk in cc["contributionCalendar"]["weeks"] for d in wk["contributionDays"]]
    return {
        "login": u["login"], "name": u["name"], "created_at": u["createdAt"], "avatar_url": u["avatarUrl"],
        "followers": u["followers"]["totalCount"], "following": u["following"]["totalCount"],
        "repo_count": u["publicRepos"]["totalCount"], "stars": sum(r["stars"] for r in repos),
        "commits": sum(yd[f"y{y}"]["totalCommitContributions"] for y in years) if years else 0,
        "prs": u["pullRequests"]["totalCount"], "issues": u["issues"]["totalCount"],
        "calendar": {"total": cc["contributionCalendar"]["totalContributions"], "days": days},
        "years": [{"year": y, "total": yd[f"y{y}"]["contributionCalendar"]["totalContributions"]} for y in years],
        "languages": sorted(({"name": k, "bytes": v[0], "color": v[1]} for k, v in langs.items()),
                            key=lambda x: (-x["bytes"], x["name"])),
        "repos": repos, "achievements": fetch_achievements(login), "source": "graphql",
    }


ACH_DESC = {
    "Pull Shark": "Opened pull requests that have been merged.",
    "Starstruck": "Created a repository that has many stars.",
    "Pair Extraordinaire": "Coauthored commits on merged pull requests.",
    "Galaxy Brain": "Answered discussions.",
    "YOLO": "Merged a pull request without code review.",
    "Quickdraw": "Closed an issue or pull request within 5 minutes of opening.",
    "Public Sponsor": "Sponsored an open source contributor through GitHub Sponsors.",
    "Heart On Your Sleeve": "Reacted to something with a heart emoji.",
    "Open Sourcerer": "Had pull requests merged in multiple public repositories.",
    "Arctic Code Vault Contributor": "Code included in the 2020 GitHub Archive Program.",
    "Mars 2020 Contributor": "Code used in the 2020 Mars Helicopter mission.",
}
LOCKED = ["Pull Shark", "Quickdraw", "YOLO", "Pair Extraordinaire"]


def fetch_achievements(login):
    raw, _ = http(f"https://github.com/{login}?tab=achievements")
    if not raw:
        return None
    page = raw.decode("utf-8", "replace")
    found, seen = [], set()
    hits = list(re.finditer(r'alt="Achievement: ([^"]+)"', page))
    for i, m in enumerate(hits):
        name = html.unescape(m.group(1)).strip()
        if name in seen:
            continue
        seen.add(name)
        chunk = page[m.end(): hits[i + 1].start() if i + 1 < len(hits) else m.end() + 1500]
        tier = re.search(r"achievement-tier-label--(\w+)", chunk)
        count = re.search(r">\s*x(\d+)\s*<", chunk)
        found.append({"name": name, "tier": tier.group(1) if tier else "default",
                      "count": int(count.group(1)) if count else 1})
    return found


def fetch_platform(key, user):
    j = lambda raw: json.loads(raw) if raw else None  # noqa: E731
    try:
        if key == "leetcode":
            q = {"query": "query($u:String!){matchedUser(username:$u){submitStatsGlobal{acSubmissionNum{difficulty count}}"
                          " profile{ranking}} userContestRanking(username:$u){rating}}", "variables": {"u": user}}
            raw, _ = http("https://leetcode.com/graphql", data=json.dumps(q).encode(),
                          headers={"Content-Type": "application/json", "Referer": "https://leetcode.com"})
            d = (j(raw) or {}).get("data") or {}
            mu = d.get("matchedUser")
            if not mu:
                return None
            ac = {x["difficulty"]: x["count"] for x in mu["submitStatsGlobal"]["acSubmissionNum"]}
            rating = (d.get("userContestRanking") or {}).get("rating")
            return {"solved": ac.get("All"), "easy": ac.get("Easy"), "medium": ac.get("Medium"),
                    "hard": ac.get("Hard"), "rating": round(rating) if rating else None,
                    "ranking": mu["profile"]["ranking"]}
        if key == "codechef":
            raw, _ = http(f"https://www.codechef.com/users/{user}")
            if not raw:
                return None
            p = raw.decode("utf-8", "replace")
            r = re.search(r'class="rating-number"[^>]*>\s*(\d+)', p)
            st = re.search(r"(\d)\s*★", p)
            hi = re.search(r"Highest Rating\s*(\d+)", p)
            if not r:
                return None
            return {"rating": int(r.group(1)), "stars": int(st.group(1)) if st else None,
                    "highest": int(hi.group(1)) if hi else None}
        if key == "geeksforgeeks":
            raw, _ = http(f"https://www.geeksforgeeks.org/user/{user}/")
            if not raw:
                return None
            p = raw.decode("utf-8", "replace")
            s = re.search(r'"total_problems_solved"\s*:\s*(\d+)', p)
            sc = re.search(r'"score"\s*:\s*(\d+)', p)
            if not s:
                return None
            return {"solved": int(s.group(1)), "score": int(sc.group(1)) if sc else None}
        if key == "hackerrank":
            raw, _ = http(f"https://www.hackerrank.com/rest/hackers/{user}/badges")
            d = j(raw)
            if not d or "models" not in d:
                return None
            return {"badges": len(d["models"]), "stars": sum(int(b.get("stars") or 0) for b in d["models"])}
    except (ValueError, KeyError, TypeError) as e:
        print(f"  ! {key}: {e}", file=sys.stderr)
    return None


def normalise(data):
    cal = data.get("calendar")
    if cal and cal.get("days"):
        days = sorted(cal["days"], key=lambda d: d["date"])
        if any("level" not in d for d in days):
            nz = sorted(d["count"] for d in days if d["count"] > 0)
            if nz:
                q = [nz[min(len(nz) - 1, int(len(nz) * p))] for p in (.25, .5, .75)]
                for d in days:
                    c = d["count"]
                    d["level"] = 0 if c == 0 else 1 if c <= q[0] else 2 if c <= q[1] else 3 if c <= q[2] else 4
        cal["days"] = days
        if cal.get("total") is None:
            cal["total"] = sum(d["count"] for d in days)
    return data


def weeks_of(days):
    """Group calendar days into Sunday-start weeks: list of 7-slot lists."""
    if not days:
        return []
    first = parse_date(days[0]["date"])
    start = first - dt.timedelta(days=(first.weekday() + 1) % 7)
    out = []
    for d in days:
        dd = parse_date(d["date"])
        wi, wd = (dd - start).days // 7, (dd.weekday() + 1) % 7
        while len(out) <= wi:
            out.append([None] * 7)
        out[wi][wd] = d
    return out


def streaks(days):
    best = cur = run = 0
    for d in days:
        run = run + 1 if d["count"] > 0 else 0
        best = max(best, run)
    for d in reversed(days):
        if d["count"] > 0:
            cur += 1
        elif parse_date(d["date"]) == TODAY and cur == 0:
            continue
        else:
            break
    return best, cur


def age(created):
    c = parse_date(created)
    if not c:
        return None
    y, m, d = TODAY.year - c.year, TODAY.month - c.month, TODAY.day - c.day
    if d < 0:
        m -= 1
        prev = (TODAY.replace(day=1) - dt.timedelta(days=1))
        d += prev.day
    if m < 0:
        y -= 1
        m += 12
    return y, m, d, (TODAY - c).days


def repo(data, name):
    for r in data.get("repos") or []:
        if r["name"].lower() == str(name).lower():
            return r
    return None


def fill_tokens(text, data):
    return re.sub(r"\{(commits|repos|stars)\}",
                  lambda m: fmt(data.get({"repos": "repo_count"}.get(m.group(1), m.group(1)))), text)


# ----------------------------------------------------------------- 1 hero
def card_hero(cfg, data, avatar):
    c = Card("hero", 600, f"{cfg['name']}: building what's next",
             f"{cfg['name']}, {' / '.join(cfg['roles'])}. {cfg.get('college') or ''} {cfg.get('location') or ''}.")
    frame(c, glows=[(905, 300, 390, LIME, .11), (110, 620, 460, ICE, .07), (1180, 20, 260, LAV, .07)])
    nroles = max(1, len(cfg["roles"]))
    a = 100 / nroles
    c.css.append(f".tick{{animation:tick {3 * nroles}s infinite backwards}}"
                 f"@keyframes tick{{0%{{opacity:0;transform:translateY(12px)}}"
                 f"{a * .1:.2f}%,{a * .9:.2f}%{{opacity:1;transform:none}}"
                 f"{a:.2f}%,100%{{opacity:0;transform:translateY(-12px)}}}}"
                 ".mer{animation:mer 18s ease-in-out infinite}"
                 "@keyframes mer{0%{transform:scaleX(1)}50%{transform:scaleX(-1)}100%{transform:scaleX(1)}}"
                 ".ink{animation:ink 2.4s cubic-bezier(.4,0,.2,1) backwards}"
                 "@keyframes ink{from{stroke-dasharray:900;stroke-dashoffset:900}to{stroke-dasharray:900;stroke-dashoffset:0}}")
    # ---- status chip with avatar
    handle = f"@{cfg['username']}"
    status = cfg.get("status") or "ONLINE"
    w1 = tw("mono", handle, 11.5)
    w2 = tw("monob", status, 10.5, 1.2)
    cw = 46 + w1 + 30 + w2 + 18
    chip = [glass(56, 40, cw, 40, r=20, op=.045)]
    if avatar:
        c.defs.append('<clipPath id="av"><circle cx="76" cy="60" r="13"/></clipPath>')
        chip.append(f'<image href="{avatar}" x="63" y="47" width="26" height="26" clip-path="url(#av)" preserveAspectRatio="xMidYMid slice"/>'
                    f'<circle cx="76" cy="60" r="13.5" stroke="{LIME}" stroke-opacity=".8"/>')
    else:
        chip.append(f'<circle cx="76" cy="60" r="13" fill="{LIME}" fill-opacity=".15" stroke="{LIME}"/>')
    chip.append(c.t(98, 64, handle, "mono", 11.5, SIL, op=.85))
    dx = 98 + w1 + 16
    chip.append(f'<circle cx="{n(dx)}" cy="60" r="4" fill="{LIME}"/><circle cx="{n(dx)}" cy="60" r="8" fill="{LIME}" fill-opacity=".25" class="pulse"/>')
    chip.append(c.t(dx + 12, 64, status, "monob", 10.5, LIME, ls=1.2))
    c.add(f'<g class="rv">{"".join(chip)}</g>')
    c.add(c.t(W - 56, 64, f"DEVELOPER UNIVERSE / {TODAY.year}.{TODAY.month:02d}", "mono", 10.5, SIL,
              anchor="end", op=.4, ls=1.5, cls="fd"))
    # ---- intro words
    intro = cfg.get("intro") or "BUILDING WHAT’S NEXT."
    isz = fit("disp", intro, 40, 600, ls=1)
    x = 56
    for i, word in enumerate(intro.split(" ")):
        tail = word.endswith(".")
        core = word[:-1] if tail else word
        g = c.t(x, 150, core, "disp", isz, SIL, ls=1)
        wx = x + tw("disp", core, isz, 1) + 1
        if tail:
            g += c.t(wx, 150, ".", "disp", isz, LIME)
            wx += tw("disp", ".", isz)
        c.add(f'<g class="rv" style="animation-delay:{.25 + i * .12:.2f}s">{g}</g>')
        x = wx + tw("disp", " ", isz) + 2
    # ---- oversized name
    parts = cfg["name"].upper().split(" ", 1)
    first, last = parts[0], (parts[1] if len(parts) > 1 else "")
    nsz = min(fit("disp", first, 98, 590, ls=-2), fit("disp", last, 98, 590, ls=-2) if last else 98)
    c.add(c.t(52, 252, first, "disp", nsz, SIL, ls=-2, cls="rv", style="animation-delay:.6s"))
    if last:
        # stroke under a solid fill = a clean outer outline even on variable fonts with overlapping contours
        c.add(c.t(52, 252 + nsz * .9, last, "disp", nsz, "none", ls=-2, cls="ink",
                  extra=f'stroke="{LIME}" stroke-width="3" stroke-linejoin="round" style="animation-delay:.9s"'),
              c.t(52, 252 + nsz * .9, last, "disp", nsz, BG, ls=-2))
    ny = 252 + nsz * .9
    # ---- role ticker
    ry = ny + 56
    c.add(f'<rect x="56" y="{n(ry - 19)}" width="3" height="24" fill="{LIME}" class="blink"/>')
    c.add(c.t(70, ry - 24, "ROLE://", "mono", 10, MUTED, ls=1.5, cls="fd", style="animation-delay:1.2s"))
    for i, role in enumerate(cfg["roles"]):
        rs = fit("bodyb", role, 21, 560)
        c.add(c.t(70, ry, role, "bodyb", rs, SIL, cls="tick", op=None,
                  style=f"animation-delay:{1.4 + i * 3:.1f}s", extra='' if i == 0 else 'opacity="0"'))
    # ---- info grid
    gy = ry + 38
    c.add(f'<path d="M56 {n(gy)}H660" stroke="{SIL}" stroke-opacity=".12"/>'
          f'<path d="M56 {n(gy - 4)}v8M660 {n(gy - 4)}v8" stroke="{SIL}" stroke-opacity=".3"/>')
    cols = [("COLLEGE", cfg.get("college")), ("LOCATION", cfg.get("location")), ("YEAR", cfg.get("year"))]
    if cfg.get("learning"):
        cols.append(("LEARNING", cfg["learning"]))
    else:
        latest = max(data.get("repos") or [], key=lambda r: r.get("pushed_at") or "", default=None)
        if latest:
            proj = next((p for p in cfg.get("projects", []) if p.get("repo") == latest["name"]), None)
            cols.append(("NOW SHIPPING", proj["title"] if proj else latest["name"]))
    cols = [(k, v) for k, v in cols if v]
    vs = 15
    while vs > 11 and sum(max(tw("mono", k, 9.5, 1.5), tw("body", v, vs)) for k, v in cols) + 30 * (len(cols) - 1) > 604:
        vs -= .5
    x = 56
    for i, (k, v) in enumerate(cols):
        cell = c.t(x, gy + 26, k, "mono", 9.5, MUTED, ls=1.5) + c.t(x, gy + 48, v, "body", vs, SIL)
        c.add(f'<g class="rv" style="animation-delay:{1.3 + i * .1:.2f}s">{cell}</g>')
        x += max(tw("mono", k, 9.5, 1.5), tw("body", v, vs)) + 30
    if cfg.get("philosophy"):
        py = gy + 92
        ph = wrap("body", f"“{cfg['philosophy']}”", 14.5, 580, 2)
        g = c.t(56, py, "//", "monob", 12, LIME)
        g += "".join(c.t(80, py + i * 21, line, "body", 14.5, SIL, op=.62) for i, line in enumerate(ph))
        c.add(f'<g class="fd" style="animation-delay:1.8s">{g}</g>')
    # ---- planet system
    cx, cy, R = 905, 300, 104
    c.defs.append(
        f'<radialGradient id="pl" cx=".34" cy=".3" r=".8"><stop offset="0" stop-color="#2A4A73"/>'
        f'<stop offset=".45" stop-color="#12223F"/><stop offset="1" stop-color="#060A16"/></radialGradient>'
        f'<radialGradient id="atm"><stop offset=".72" stop-color="{ICE}" stop-opacity="0"/>'
        f'<stop offset=".86" stop-color="{ICE}" stop-opacity=".16"/><stop offset="1" stop-color="{ICE}" stop-opacity="0"/></radialGradient>'
        f'<clipPath id="pc"><circle r="{R}"/></clipPath>')
    # rotating coordinate system
    ticks = []
    for d in range(0, 360, 5):
        ln = 12 if d % 30 == 0 else 5
        a_ = math.radians(d)
        r1, r2 = 228, 228 - ln
        ticks.append(f"M{n(r1 * math.cos(a_))} {n(r1 * math.sin(a_))}L{n(r2 * math.cos(a_))} {n(r2 * math.sin(a_))}")
    # degree labels stay still (the tick ring rotates); the 000 label is left out so it never sits under the caption
    labels = "".join(c.t(244 * math.cos(math.radians(d)), 244 * math.sin(math.radians(d)) + 3, f"{(d + 90) % 360:03d}\u00b0",
                         "mono", 8.5, SIL, anchor="middle", op=.35) for d in (0, 90, 180))
    c.add(f'<g transform="translate({cx} {cy})">'
          f'<path d="M-250 0H250M0 -250V250" stroke="{SIL}" stroke-opacity=".07" stroke-dasharray="2 6"/>'
          f'<g class="fb spin" style="animation-duration:150s"><circle r="252" stroke="none"/>'
          f'<circle r="228" stroke="{SIL}" stroke-opacity=".09"/><path d="{" ".join(ticks)}" stroke="{SIL}" stroke-opacity=".22"/></g>{labels}'
          f'<g class="fb spinr" style="animation-duration:90s"><circle r="168" stroke="{ICE}" stroke-opacity=".12" stroke-dasharray="1 7"/></g>'
          f'</g>')
    c.add(c.t(cx + 254, cy - 6, "x", "mono", 10, SIL, op=.35))
    # orbital rings (category ecosystems), back halves first
    tech = cfg.get("technologies", {})
    cats = list(tech.items())[:3]
    rings = [(206, 58, -16, 26, LIME), (172, 46, 24, 21, ICE), (226, 74, -4, 34, LAV)]
    back, front, still = [], [], []
    for ri, (rx, ry_, rot, dur, col) in enumerate(rings):
        tr = f'translate({cx} {cy}) rotate({rot})'
        back.append(f'<g transform="{tr}"><ellipse rx="{rx}" ry="{ry_}" stroke="{col}" stroke-opacity=".22"/></g>')
        front.append(f'<g transform="{tr}"><path d="M{-rx} 0A{rx} {ry_} 0 0 0 {rx} 0" stroke="{col}" stroke-opacity=".55" stroke-width="1.2"/></g>')
        items = [t["icon"] for t in (cats[ri][1] if ri < len(cats) else [])][:2]
        path = f"M{-rx} 0A{rx} {ry_} 0 1 0 {rx} 0A{rx} {ry_} 0 1 0 {-rx} 0"
        for k, ic in enumerate(items):
            begin = -dur * (k / len(items) + ri * .17)
            for layer, vals, sink in (("front", "1;0", front), ("back", "0;1", back)):
                sink.append(
                    f'<g class="mo" transform="{tr}"><g opacity="{vals[0]}">'
                    f'<animate attributeName="opacity" values="{vals}" keyTimes="0;.5" calcMode="discrete" dur="{dur}s" begin="{begin:.2f}s" repeatCount="indefinite"/>'
                    f'<g><animateMotion path="{path}" dur="{dur}s" begin="{begin:.2f}s" repeatCount="indefinite"/>'
                    f'<g transform="rotate({-rot})">{token(ic, 0, 0, 12 if layer == "front" else 10, ring=col)}</g></g></g></g>')
            th = math.radians(40 + 100 * k + 25 * ri)
            still.append(f'<g class="st" transform="{tr}"><g transform="translate({n(rx * math.cos(th))} {n(ry_ * math.sin(th))}) rotate({-rot})">'
                         f'{token(ic, 0, 0, 12, ring=col)}</g></g>')
    # satellite
    srx, sry, srot, sdur = 150, 44, 38, 11
    spath = f"M{-srx} 0A{srx} {sry} 0 1 0 {srx} 0A{srx} {sry} 0 1 0 {-srx} 0"
    sat = (f'<circle r="9" fill="{LIME}" fill-opacity=".18"/><rect x="-4" y="-4" width="8" height="8" fill="{LIME}" transform="rotate(45)"/>'
           f'<rect x="-15" y="-2" width="8" height="4" fill="{SIL}" fill-opacity=".85"/><rect x="7" y="-2" width="8" height="4" fill="{SIL}" fill-opacity=".85"/>')
    str_ = f'translate({cx} {cy}) rotate({srot})'
    back.append(f'<g transform="{str_}"><ellipse rx="{srx}" ry="{sry}" stroke="{LIME}" stroke-opacity=".3" stroke-dasharray="3 5"/></g>')
    for layer, vals, sink in (("front", "1;0", front), ("back", "0;1", back)):
        sink.append(f'<g class="mo" transform="{str_}"><g opacity="{vals[0]}">'
                    f'<animate attributeName="opacity" values="{vals}" keyTimes="0;.5" calcMode="discrete" dur="{sdur}s" repeatCount="indefinite"/>'
                    f'<g><animateMotion path="{spath}" dur="{sdur}s" rotate="auto" repeatCount="indefinite"/>{sat}</g></g></g>')
    still.append(f'<g class="st" transform="{str_}"><g transform="translate({n(srx * math.cos(1.1))} {n(sry * math.sin(1.1))}) rotate(60)">{sat}</g></g>')
    # planet body
    dots = []
    for gy_ in range(-R + 6, R, 12):
        for gx_ in range(-R + 6, R, 12):
            rr = math.hypot(gx_, gy_) / R
            if rr < .97:
                dots.append(f'<circle cx="{gx_}" cy="{gy_}" r="1.3" fill="{ICE}" fill-opacity="{n(.06 + .3 * (1 - rr * rr) ** .8)}"/>')
    lats = "".join(f'<ellipse cy="{n(R * math.sin(math.radians(l)))}" rx="{n(R * math.cos(math.radians(l)))}" '
                   f'ry="{n(R * math.cos(math.radians(l)) * .2)}" stroke="{ICE}" stroke-opacity=".2"/>' for l in (-60, -30, 0, 30, 60))
    mers = "".join(f'<ellipse rx="{R}" ry="{R}" class="fb mer" transform="scale({n(math.cos(math.radians(k * 30)))} 1)" '
                   f'stroke="{ICE}" stroke-opacity=".24" style="animation-delay:{-k * 3}s"/>' for k in range(6))
    cities = "".join(f'<circle cx="{x_}" cy="{y_}" r="2.4" fill="{LIME}" class="pulse" style="animation-delay:{dl}s"/>'
                     for x_, y_, dl in ((-34, -22, 0), (28, 18, .8), (-8, 52, 1.6), (46, -40, 2.2)))
    planet = (f'<g transform="translate({cx} {cy})"><circle r="{R + 26}" fill="url(#atm)"/><circle r="{R}" fill="url(#pl)"/>'
              f'<g transform="rotate(-20)" clip-path="url(#pc)">{"".join(dots)}{lats}{mers}{cities}</g>'
              f'<circle r="{R}" stroke="{ICE}" stroke-opacity=".55" stroke-width="1.2"/>'
              f'<path d="M{-R * .72} {-R * .69}A{R} {R} 0 0 1 {R * .86} {-R * .5}" stroke="{SIL}" stroke-opacity=".45" stroke-width="1.6"/></g>')
    c.add(f'<g class="fd" style="animation-delay:.3s">{"".join(back)}{planet}{"".join(front)}{"".join(still)}</g>')
    # floating symbols
    for i, (sx, sy, sym, col) in enumerate(((708, 128, "{ }", ICE), (1104, 150, "</>", LAV), (690, 470, "λ", LIME),
                                            (1118, 448, "01", ICE), (1002, 96, "#", LAV), (786, 540, "( )", ICE))):
        c.add(f'<g class="bob" style="animation-delay:{-i * 1.1:.1f}s;animation-duration:{6 + i % 3}s">'
              f'{c.t(sx, sy, sym, "mono", 15, col, op=.42)}</g>')
    lx = 690
    for (cat, _), (_, _, _, _, col) in zip(cats, rings):
        c.add(f'<circle cx="{lx + 3}" cy="569" r="3" fill="{col}"/>',
              c.t(lx + 12, 572, cat.upper(), "mono", 9.5, SIL, op=.45, ls=1.2))
        lx += 12 + tw("mono", cat.upper(), 9.5, 1.2) + 20
    if cfg.get("coordinates"):
        c.add(c.t(W - 56, 572, f"{cfg['coordinates'].upper()} — {(cfg.get('location') or '').split(',')[0].upper()}",
                  "mono", 9.5, SIL, anchor="end", op=.35, ls=1))
    return c


# ----------------------------------------------------------------- 2 analytics
def card_analytics(cfg, data):
    c = Card("analytics", 780, "GitHub performance",
             f"Contributions last year {fmt((data.get('calendar') or {}).get('total'))}, commits {fmt(data.get('commits'))}, "
             f"pull requests {fmt(data.get('prs'))}, issues {fmt(data.get('issues'))}, repositories {fmt(data.get('repo_count'))}, "
             f"stars {fmt(data.get('stars'))}, followers {fmt(data.get('followers'))}.")
    frame(c, glows=[(600, 400, 330, ICE, .07), (600, 400, 160, LIME, .06)])
    src = f"@{cfg['username']} · SYNCED {TODAY.isoformat()}" if data.get("source") != "none" else "LIVE DATA NOT AVAILABLE"
    header(c, "02", "ANALYTICS ARCHITECTURE", "GitHub Performance", right=src)
    cx, cy = 600, 405
    cal = data.get("calendar") or {}
    weeks = weeks_of(cal.get("days") or [])
    wt = [sum(d["count"] for d in wk if d) for wk in weeks]
    mx = max(wt) if wt else 0
    # rings and ticks
    c.add(f'<g transform="translate({cx} {cy})">'
          f'<circle r="96" fill="{SIL}" fill-opacity=".03" stroke="{SIL}" stroke-opacity=".14"/>'
          f'<circle r="186" stroke="{SIL}" stroke-opacity=".08"/>'
          f'<g class="fb spin" style="animation-duration:80s"><circle r="200" stroke="none"/><circle r="196" stroke="{ICE}" stroke-opacity=".25" stroke-dasharray="2 10"/></g>'
          f'<g class="fb spinr" style="animation-duration:50s"><circle r="104" stroke="none"/><circle r="104" stroke="{LIME}" stroke-opacity=".3" stroke-dasharray="40 286"/></g></g>')
    bars = []
    nw = max(1, len(weeks))
    for i, v in enumerate(wt):
        ang = math.radians(-90 + 360 * (i + .5) / nw)
        ln = 3 if v == 0 or mx == 0 else 10 + 64 * math.sqrt(v / mx)
        r1, r2 = 112, 112 + ln
        lvl = 0 if v == 0 or mx == 0 else v / mx
        col = DIM if v == 0 else mix(ICE, LIME, min(1, lvl * 1.25))
        bars.append(f'<line x1="{n(cx + r1 * math.cos(ang))}" y1="{n(cy + r1 * math.sin(ang))}" x2="{n(cx + r2 * math.cos(ang))}" '
                    f'y2="{n(cy + r2 * math.sin(ang))}" stroke="{col}" stroke-width="4.2" stroke-linecap="round" pathLength="100" '
                    f'class="draw" style="animation-delay:{.4 + i * .025:.2f}s;animation-duration:1s"/>')
    c.add("".join(bars))
    # month labels around
    seen = set()
    for i, wk in enumerate(weeks):
        d0 = next((d for d in wk if d), None)
        if not d0:
            continue
        m = parse_date(d0["date"]).month
        if m in seen or i == 0:
            seen.add(m)
            continue
        seen.add(m)
        ang = math.radians(-90 + 360 * i / nw)
        c.add(c.t(cx + 214 * math.cos(ang), cy + 214 * math.sin(ang) + 3, MONTHS[m - 1], "mono", 8.5, SIL,
                  anchor="middle", op=.4))
    if not weeks:
        c.add(c.t(cx, cy + 150, "contribution calendar unavailable", "mono", 10, MUTED, anchor="middle"))
    # radar sweep
    c.add(f'<g transform="translate({cx} {cy})"><g class="fb spin mo" style="animation-duration:12s"><circle r="186" stroke="none"/>'
          f'<path d="M0 0L0 -186" stroke="{LIME}" stroke-opacity=".35"/><circle cy="-186" r="2.5" fill="{LIME}"/></g></g>')
    total = cal.get("total")
    c.add(odometer(c, cx, cy + 10, total, "disp", 50, SIL, "middle", .5))
    c.add(c.t(cx, cy + 36, "CONTRIBUTIONS · LAST YEAR", "mono", 8.5, MUTED, anchor="middle", ls=1.2))
    days = cal.get("days") or []
    if days and max(d["count"] for d in days) > 0:
        pk = max(days, key=lambda d: (d["count"], d["date"]))
        pd = parse_date(pk["date"])
        c.add(c.t(cx, cy - 46, f"PEAK {pk['count']} · {pd.day} {MONTHS[pd.month - 1]}", "mono", 9, LIME, anchor="middle", ls=1))
    # metric panels
    metrics = [("TOTAL COMMITS", data.get("commits"), "all years", LIME), ("PULL REQUESTS", data.get("prs"), "opened", ICE),
               ("ISSUES", data.get("issues"), "opened", LAV), ("REPOSITORIES", data.get("repo_count"), "public", ICE),
               ("STARS EARNED", data.get("stars"), "across repos", LIME), ("FOLLOWERS", data.get("followers"), "network", LAV)]
    vals = [v for _, v, _, _ in metrics if v]
    top = max(vals) if vals else 1
    pw, ph = 236, 92
    for i, (lab, v, sub, col) in enumerate(metrics):
        left = i < 3
        px = 56 if left else W - 56 - pw
        py = 200 + (i % 3) * 132
        frac = 0 if not v else math.sqrt(v / top)
        ex = px + pw if left else px
        ang = math.radians(180 - (i % 3 - 1) * 32) if left else math.radians((i % 3 - 1) * 32)
        tx, ty = cx + 190 * math.cos(ang), cy + 190 * math.sin(ang)
        mid = ex + (30 if left else -30)
        conn = (f'<path d="M{n(ex)} {py + ph / 2}H{n(mid)}L{n(tx)} {n(ty)}" stroke="{SIL}" stroke-opacity=".18"/>'
                f'<circle cx="{n(tx)}" cy="{n(ty)}" r="3" fill="{col}"/><circle cx="{n(mid)}" cy="{py + ph / 2}" r="2" fill="{SIL}" fill-opacity=".5"/>')
        arc_r = 19
        circ = 2 * math.pi * arc_r
        rcx, rcy = px + pw - 36, py + ph / 2
        ring = (f'<circle cx="{n(rcx)}" cy="{n(rcy)}" r="{arc_r}" stroke="{SIL}" stroke-opacity=".1" stroke-width="3"/>'
                f'<circle cx="{n(rcx)}" cy="{n(rcy)}" r="{arc_r}" stroke="{col}" stroke-width="3" stroke-linecap="round" '
                f'stroke-dasharray="{n(circ * frac)} {n(circ)}" transform="rotate(-90 {n(rcx)} {n(rcy)})"/>'
                f'<circle cx="{n(rcx)}" cy="{n(rcy)}" r="3" fill="{col}" fill-opacity=".8"/>')
        panel = (glass(px, py, pw, ph) + c.t(px + 20, py + 28, lab, "mono", 9.5, MUTED, ls=1.4)
                 + odometer(c, px + 20, py + 68, v, "disp", 32, SIL, "start", .6 + i * .1)
                 + (c.t(px + 20 + tw("disp", fmt(v), 32) + 10, py + 68, sub, "mono", 9.5, col, op=.8)
                    if 20 + tw("disp", fmt(v), 32) + 10 + tw("mono", sub, 9.5) < pw - 36 - arc_r - 14 else "") + ring)
        c.add(f'<g class="rv" style="animation-delay:{.3 + i * .1:.2f}s">{conn}'
              f'<g class="bob" style="animation-delay:{-i * .9:.1f}s;animation-duration:{7 + i % 3}s">{panel}</g></g>')
    # bottom: account age + yearly comparison
    by = 676
    c.add(f'<path d="M56 {by - 46}H{W - 56}" stroke="{SIL}" stroke-opacity=".1"/><path d="M600 {by - 30}V{by + 70}" stroke="{SIL}" stroke-opacity=".1"/>')
    c.add(c.t(56, by - 14, "ACCOUNT AGE", "mono", 9.5, MUTED, ls=1.4))
    ag = age(data.get("created_at"))
    if ag:
        y_, m_, d_, total_days = ag
        x = 56
        for val, unit in ((y_, "Y"), (m_, "M"), (d_, "D")):
            s = f"{val:02d}"
            c.add(odometer(c, x, by + 32, s, "disp", 38, SIL, "start", .8))
            x += tw("disp", s, 38) + 4
            c.add(c.t(x, by + 32, unit, "monob", 13, LIME))
            x += tw("monob", unit, 13) + 18
        cd = parse_date(data["created_at"])
        c.add(c.t(56, by + 58, f"SINCE {cd.day} {MONTHS[cd.month - 1]} {cd.year} · {total_days:,} DAYS ON GITHUB",
                  "mono", 9.5, SIL, op=.5, ls=1))
    else:
        c.add(c.t(56, by + 32, "—", "disp", 38, SIL))
    c.add(c.t(640, by - 14, "YEARLY DEVELOPMENT ACTIVITY", "mono", 9.5, MUTED, ls=1.4))
    years = (data.get("years") or [])[-3:]
    if years:
        ymx = max(1, max(y["total"] for y in years))
        rowh = 26 if len(years) > 1 else 30
        for i, yr in enumerate(years):
            yy = by + 10 + i * rowh
            bw = max(4, 330 * yr["total"] / ymx)
            delta = ""
            if i > 0 and years[i - 1]["total"]:
                pct = round(100 * (yr["total"] - years[i - 1]["total"]) / years[i - 1]["total"])
                delta = f"{'▲' if pct >= 0 else '▼'} {abs(pct)}%"
            c.add(c.t(640, yy + 9, str(yr["year"]), "monob", 11, SIL, op=.8),
                  f'<rect x="690" y="{yy}" width="{n(bw)}" height="11" rx="5.5" fill="url(#yb)" class="fb" '
                  f'style="transform-origin:left center;animation:grow 1.2s cubic-bezier(.2,.8,.2,1) {1 + i * .15:.2f}s backwards"/>',
                  c.t(700 + bw, yy + 10, f"{yr['total']:,}", "mono", 10.5, SIL),
                  c.t(W - 56, yy + 10, delta, "monob", 10, LIME if "▲" in delta else LAV, anchor="end") if delta else "")
        c.defs.append(f'<linearGradient id="yb" x1="0" x2="1"><stop offset="0" stop-color="{ICE}"/><stop offset="1" stop-color="{LIME}"/></linearGradient>')
        if len(years) == 1:
            c.add(c.t(640, by + 58, "FIRST YEAR ON GITHUB — COMPARISON BEGINS NEXT YEAR", "mono", 9.5, SIL, op=.5, ls=1))
    else:
        c.add(c.t(640, by + 32, "—", "disp", 38, SIL))
    return c


# ----------------------------------------------------------------- 3 technologies
def card_tech(cfg, data):
    tech = cfg.get("technologies") or {}
    cats = list(tech.items())[:3]
    c = Card("technologies", 640, "Tech ecosystem",
             "; ".join(f"{k}: {', '.join(t['name'] for t in v)}" for k, v in cats))
    frame(c, glows=[(210, 330, 220, LIME, .05), (600, 330, 220, ICE, .05), (990, 330, 220, LAV, .05)])
    langs = data.get("languages") or []
    tot = sum(l["bytes"] for l in langs)
    right = f"{tot / 1000:,.0f} KB OF CODE ANALYSED" if tot else None
    header(c, "03", "ORBITAL TECHNOLOGY MAP", "Tech Ecosystem", right=right)
    share = {l["name"]: 100 * l["bytes"] / tot for l in langs} if tot else {}
    accents = [LIME, ICE, LAV]
    for si, (cat, items) in enumerate(cats):
        cx, cy, col = 210 + si * 390, 318, accents[si]
        k = len(items)
        per = 2.6
        period = per * max(1, k)
        orb_r = 112
        spin_cls = "spin" if si % 2 == 0 else "spinr"
        counter = "spinr" if si % 2 == 0 else "spin"
        dur = 46 + si * 8
        tokens = []
        for i, t in enumerate(items):
            a_ = math.radians(-90 + 360 * i / max(1, k))
            tx, ty = orb_r * math.cos(a_), orb_r * math.sin(a_)
            hi = (f'<circle r="31" stroke="{col}" stroke-width="1.5" opacity="0" '
                  f'style="animation:hl{si} {period}s {i * per:.1f}s infinite"/>') if k > 1 else ""
            tokens.append(f'<g transform="translate({n(tx)} {n(ty)})"><g class="fb {counter}" style="animation-duration:{dur}s">'
                          f'<circle r="34" stroke="none"/>{hi}{token(t["icon"], 0, 0, 23, ring=col)}</g></g>')
        if k > 1:
            on = 100 / k
            c.css.append(f"@keyframes hl{si}{{0%,{on * .92:.2f}%{{opacity:1}}{on:.2f}%,100%{{opacity:0}}}}"
                         f"@keyframes rw{si}{{0%,{on * .92:.2f}%{{fill-opacity:1}}{on:.2f}%,100%{{fill-opacity:.55}}}}"
                         f"@keyframes rm{si}{{0%,{on * .92:.2f}%{{opacity:1}}{on:.2f}%,100%{{opacity:.15}}}}")
        c.add(f'<g transform="translate({cx} {cy})" class="fd" style="animation-delay:{.2 + si * .15:.2f}s">'
              f'<circle r="{orb_r}" stroke="{SIL}" stroke-opacity=".14" stroke-dasharray="3 6"/>'
              f'<circle r="66" stroke="{col}" stroke-opacity=".14"/>'
              f'<g class="fb {spin_cls}" style="animation-duration:{dur}s"><circle r="150" stroke="none"/>'
              f'<circle r="{orb_r}" stroke="{col}" stroke-opacity=".5" stroke-width="1.4" stroke-dasharray="26 678"/>'
              f'{"".join(tokens)}</g>'
              f'<circle r="50" fill="{BG}" stroke="{col}" stroke-opacity=".6"/><circle r="44" fill="{col}" fill-opacity=".06"/>'
              f'{c.t(0, -4, cat.upper(), "monob", fit("monob", cat.upper(), 10, 80, 1.2), col, anchor="middle", ls=1.2)}'
              f'{c.t(0, 20, f"{k:02d}", "disp", 22, SIL, anchor="middle")}</g>')
        # legend list (hover substitute: rows light up in sync with the orbit highlight)
        lx0, lx1 = cx - 118, cx + 118
        for i, t in enumerate(items[:6]):
            ly = 482 + i * 23
            if t.get("lang") and t["lang"] in share:
                det = f"{share[t['lang']]:.1f}% of code"
            elif t.get("detail"):
                det = fill_tokens(t["detail"], data)
            elif t.get("level"):
                det = t["level"]
            else:
                det = ""
            anim_t = f"animation:rw{si} {period}s {i * per:.1f}s infinite" if k > 1 else ""
            anim_m = f"animation:rm{si} {period}s {i * per:.1f}s infinite" if k > 1 else ""
            nm_w = tw("bodyb", t["name"], 12.5)
            det_s = fit("mono", det, 10.5, lx1 - lx0 - nm_w - 40) if det else 10.5
            c.add(f'<rect x="{lx0 - 12}" y="{ly - 8}" width="4" height="4" fill="{col}" style="{anim_m}"/>',
                  c.t(lx0, ly, t["name"], "bodyb", 12.5, SIL, style=anim_t),
                  f'<path d="M{n(lx0 + nm_w + 8)} {ly - 3}H{n(lx1 - tw("mono", det, det_s) - 8)}" stroke="{SIL}" stroke-opacity=".14" stroke-dasharray="1 3"/>' if det else "",
                  c.t(lx1, ly, det, "mono", det_s, MUTED, anchor="end") if det else "")
    return c


# ----------------------------------------------------------------- 4 contributions
def card_contrib(cfg, data):
    cal = data.get("calendar") or {}
    days = cal.get("days") or []
    total = cal.get("total")
    c = Card("contributions", 490, "Contribution universe",
             f"{fmt(total)} contributions in the last year, shown as a 3D terrain where each block is one day.")
    frame(c, glows=[(600, 330, 420, LIME, .05), (240, 420, 300, ICE, .06)])
    header(c, "04", "CONTRIBUTION UNIVERSE", "Activity Landscape")
    c.add(odometer(c, W - 56, 112, total, "disp", 46, LIME, "end", .4))
    c.add(c.t(W - 56, 134, "CONTRIBUTIONS IN THE LAST YEAR", "mono", 9.5, SIL, anchor="end", op=.55, ls=1.2))
    weeks = weeks_of(days)
    cw, sk, dh = 17, 9, 14
    nw = max(1, len(weeks))
    span = nw * cw + 6 * sk
    ox = 56 + (W - 112 - span) / 2 + 6 * sk + 8
    oy = 272
    mxc = max((d["count"] for d in days), default=0)
    colors = [("#141C31", "#0F1628", "#0B1121")]
    for lv in range(1, 5):
        top = [mix(BG, ICE, .5), ICE, mix(ICE, LIME, .5), LIME][lv - 1]
        colors.append((top, mix(top, BG, .38), mix(top, BG, .58)))

    def P(w, d):
        return ox + w * cw - d * sk, oy + d * dh

    gp = [P(0, 0), P(nw, 0), P(nw, 7), P(0, 7)]
    c.add(f'<polygon points="{" ".join(f"{n(x - 4)},{n(y + 2)}" for x, y in gp)}" fill="{SIL}" fill-opacity=".025" stroke="{SIL}" stroke-opacity=".1"/>')
    for w4 in range(0, nw + 1, 4):
        (x1, y1), (x2, y2) = P(w4, 0), P(w4, 7)
        c.add(f'<path d="M{n(x1 - 4)} {n(y1 + 2)}L{n(x2 - 4)} {n(y2 + 2)}" stroke="{SIL}" stroke-opacity=".05"/>')
    blocks = []
    for d in range(7):
        for w, wk in enumerate(weeks):
            day = wk[d]
            if not day:
                continue
            cnt, lv = day["count"], day.get("level", 0)
            h = 2.5 if cnt == 0 or mxc == 0 else 7 + 44 * math.sqrt(cnt / mxc)
            top, front, side = colors[lv]
            (ax, ay), (bx, by) = P(w, d), P(w + 1, d)
            (cx_, cy_), (dx, dy) = P(w + 1, d + 1), P(w, d + 1)
            g = 3
            bx -= g
            cx_ -= g
            cy_ -= 3
            dy -= 3
            T = lambda x, y: f"{n(x)},{n(y - h)}"  # noqa: E731
            B = lambda x, y: f"{n(x)},{n(y)}"  # noqa: E731
            poly = (f'<polygon points="{B(dx, dy)} {B(cx_, cy_)} {T(cx_, cy_)} {T(dx, dy)}" fill="{front}"/>'
                    f'<polygon points="{B(cx_, cy_)} {B(bx, by)} {T(bx, by)} {T(cx_, cy_)}" fill="{side}"/>'
                    f'<polygon points="{T(ax, ay)} {T(bx, by)} {T(cx_, cy_)} {T(dx, dy)}" fill="{top}"'
                    + (f' stroke="{mix(top, "#FFFFFF", .35)}" stroke-opacity=".5" stroke-width=".6"' if lv else "") + "/>")
            blocks.append(f'<g class="blk" style="animation-delay:{.35 + w * .03 + d * .04:.2f}s">{poly}</g>')
    c.css.append(".blk{transform-box:fill-box;transform-origin:50% 100%;animation:build .7s cubic-bezier(.2,.8,.2,1) backwards}"
                 "@keyframes build{from{opacity:0;transform:scaleY(0)}}"
                 ".beam{animation:beam 7s linear 2.4s infinite}"
                 "@keyframes beam{0%{opacity:0;transform:translateX(0)}6%{opacity:1}68%{opacity:1}74%{opacity:0;transform:translateX(var(--bx))}100%{opacity:0;transform:translateX(var(--bx))}}")
    c.add("".join(blocks))
    if not days:
        c.add(c.t(600, 330, "Contribution calendar appears after the first live sync.", "mono", 12, MUTED, anchor="middle"))
    # labels
    seen = set()
    for w, wk in enumerate(weeks):
        d0 = next((d for d in wk if d), None)
        if not d0:
            continue
        m = parse_date(d0["date"]).month
        if m not in seen and w < nw - 1:
            seen.add(m)
            x, y = P(w, 0)
            c.add(c.t(x, y - 62, MONTHS[m - 1], "mono", 9.5, SIL, op=.45, ls=1))
    for d, lab in ((1, "MON"), (3, "WED"), (5, "FRI")):
        x, y = P(0, d)
        c.add(c.t(x - 14, y + 8, lab, "mono", 9, SIL, anchor="end", op=.4))
    # scanning beam
    (bx0, by0), (bx1, by1) = P(0, 0), P(0, 7)
    c.defs.append(f'<linearGradient id="bm" x1="0" x2="1"><stop offset="0" stop-color="{LIME}" stop-opacity="0"/>'
                  f'<stop offset=".5" stop-color="{LIME}" stop-opacity=".22"/><stop offset="1" stop-color="{LIME}" stop-opacity="0"/></linearGradient>')
    c.add(f'<g class="beam mo" opacity="0" style="--bx:{n(span + 20)}px">'
          f'<polygon points="{n(bx0 - 26)},{n(by0 - 70)} {n(bx0 + 14)},{n(by0 - 70)} {n(bx1 + 14)},{n(by1 + 6)} {n(bx1 - 26)},{n(by1 + 6)}" fill="url(#bm)"/>'
          f'<path d="M{n(bx0 - 6)} {n(by0 - 70)}L{n(bx1 - 6)} {n(by1 + 6)}" stroke="{LIME}" stroke-opacity=".7"/></g>')
    # legend and stats
    ly = 428
    c.add(c.t(56, ly + 4, "LESS", "mono", 9, SIL, op=.45))
    for lv in range(5):
        x = 92 + lv * 22
        top, front, side = colors[lv]
        c.add(f'<rect x="{x}" y="{ly - 6}" width="14" height="10" rx="2" fill="{top}" stroke="{SIL}" stroke-opacity=".08"/>')
    c.add(c.t(92 + 5 * 22 + 4, ly + 4, "MORE", "mono", 9, SIL, op=.45))
    if days:
        best, cur = streaks(days)
        active = sum(1 for d in days if d["count"] > 0)
        f0, f1 = parse_date(days[0]["date"]), parse_date(days[-1]["date"])
        stats = [("ACTIVE DAYS", active), ("LONGEST STREAK", best), ("CURRENT STREAK", cur)]
        x = W - 56
        for lab, v in reversed(stats):
            s = f"{v:,}"
            c.add(c.t(x, ly + 5, s, "disp", 18, SIL, anchor="end"))
            x -= tw("disp", s, 18) + 8
            c.add(c.t(x, ly + 4, lab, "mono", 9, MUTED, anchor="end", ls=1))
            x -= tw("mono", lab, 9, 1) + 30
        c.add(c.t(600, ly + 36, f"{f0.day} {MONTHS[f0.month - 1]} {f0.year} → {f1.day} {MONTHS[f1.month - 1]} {f1.year}",
                  "mono", 9, SIL, anchor="middle", op=.35, ls=1))
    return c


# ----------------------------------------------------------------- 5 projects
def art(c: Card, kind, x, y, w, h, col, seed):
    """Original abstract illustrations, one geometric composition per project."""
    rnd = random.Random(seed)
    cid = c.uid("ac")
    c.defs.append(f'<clipPath id="{cid}"><rect x="{n(x)}" y="{n(y)}" width="{n(w)}" height="{n(h)}" rx="12"/></clipPath>')
    cx, cy = x + w / 2, y + h / 2
    s = min(w, h)
    o = [f'<g clip-path="url(#{cid})"><rect x="{n(x)}" y="{n(y)}" width="{n(w)}" height="{n(h)}" fill="{col}" fill-opacity=".03"/>']
    for gx in range(int(x) + 20, int(x + w), 24):
        o.append(f'<path d="M{gx} {n(y)}V{n(y + h)}" stroke="{SIL}" stroke-opacity=".04"/>')
    if kind == "papers":
        labels = ["ESE", "MSE 2", "MSE 1"]
        sw, sh = s * .56, s * .36
        for i in range(3):
            px, py = cx - sw / 2 - 30 + (2 - i) * 22, cy - sh / 2 + 14 - (2 - i) * 30
            sk = sw * .22
            pts = f"{n(px + sk)},{n(py)} {n(px + sw + sk)},{n(py)} {n(px + sw)},{n(py + sh)} {n(px)},{n(py + sh)}"
            lines = "".join(f'<path d="M{n(px + sk * (1 - k / 5) + 16)} {n(py + 16 + k * sh / 6.5)}h{n(sw * (.55 if k % 2 else .7))}" '
                            f'stroke="{SIL}" stroke-opacity="{.35 if i == 2 else .15}"/>' for k in range(1, 5))
            o.append(f'<g class="bob" style="animation-delay:{-i * 1.3:.1f}s;animation-duration:{5 + i}s">'
                     f'<polygon points="{pts}" fill="{BG}" fill-opacity=".9" stroke="{ICE if i == 2 else SIL}" stroke-opacity="{.8 if i == 2 else .3}"/>'
                     f'{lines}{c.t(px + sw + sk - 14, py + 18, labels[i], "monob", 9, LIME if i == 2 else SIL, anchor="end", op=1 if i == 2 else .5, ls=1)}</g>')
        o.append(f'<g transform="translate({n(cx + sw * .42)} {n(cy + sh * .42)})"><g class="fb spin" style="animation-duration:14s">'
                 f'<circle r="30" stroke="{LIME}" stroke-opacity=".8" stroke-dasharray="4 4"/></g>'
                 f'<circle r="21" fill="{LIME}" fill-opacity=".14" stroke="{LIME}"/>'
                 f'<path d="M-9 0l6 6 12-12" stroke="{LIME}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></g>')
        o.append(f'<g class="mo"><path d="M{n(x)} 0H{n(x + w)}" stroke="{LIME}" stroke-opacity=".55">'
                 f'<animateTransform attributeName="transform" type="translate" values="0 {n(y + 10)};0 {n(y + h - 10)};0 {n(y + 10)}" dur="6s" repeatCount="indefinite"/></path></g>')
    elif kind == "neural":
        for r in (s * .42, s * .3, s * .18):
            o.append(f'<circle cx="{n(cx)}" cy="{n(cy)}" r="{n(r)}" stroke="{ICE}" stroke-opacity=".2"/>')
        nodes = []
        for i in range(9):
            a_ = i * 2.399 + .3
            rr = s * (.14 + .28 * ((i * 37) % 9) / 9)
            nodes.append((cx + rr * math.cos(a_), cy + rr * math.sin(a_)))
        edges = [(i, j) for i in range(len(nodes)) for j in range(i + 1, len(nodes))
                 if math.dist(nodes[i], nodes[j]) < s * .3]
        for k, (i, j) in enumerate(edges):
            (x1, y1), (x2, y2) = nodes[i], nodes[j]
            o.append(f'<path d="M{n(x1)} {n(y1)}L{n(x2)} {n(y2)}" stroke="{SIL}" stroke-opacity=".18"/>'
                     f'<path d="M{n(x1)} {n(y1)}L{n(x2)} {n(y2)}" pathLength="100" stroke="{LIME}" stroke-width="1.6" '
                     f'stroke-dasharray="10 90" class="sweep" style="animation-duration:{2.4 + k % 4 * .6:.1f}s;animation-delay:{-k * .37:.2f}s"/>')
        o.append(f'<path d="M{n(cx)} {n(cy)}" />')
        for i, (nx, ny) in enumerate(nodes):
            o.append(f'<circle cx="{n(nx)}" cy="{n(ny)}" r="{4 if i % 3 else 5.5}" fill="{BG}" stroke="{ICE if i % 3 else LIME}" stroke-width="1.5"/>')
        o.append(f'<circle cx="{n(cx)}" cy="{n(cy)}" r="9" fill="{LIME}"/><circle cx="{n(cx)}" cy="{n(cy)}" r="18" fill="{LIME}" fill-opacity=".2" class="pulse"/>')
    elif kind == "blocks":
        for i in range(6):
            for j in range(4):
                bh = 6 + rnd.random() * 30
                bx, by = x + 30 + i * (w - 60) / 6 + j * 8, y + h - 30 - j * 12
                o.append(f'<rect x="{n(bx)}" y="{n(by - bh)}" width="{n((w - 60) / 6 - 8)}" height="{n(bh)}" rx="2" '
                         f'fill="{mix(ICE, LIME, rnd.random())}" fill-opacity="{n(.25 + .5 * rnd.random())}"/>')
    else:  # orbit
        for k in range(4):
            r = s * (.12 + k * .09)
            o.append(f'<g transform="translate({n(cx)} {n(cy)})"><g class="fb {"spin" if k % 2 else "spinr"}" style="animation-duration:{18 + k * 6}s">'
                     f'<circle r="{n(r + 6)}" stroke="none"/><circle r="{n(r)}" stroke="{ICE}" stroke-opacity=".3" stroke-dasharray="{n(r * .8)} {n(r * .4)}"/>'
                     f'<circle cx="{n(r)}" r="3.5" fill="{LIME if k % 2 else ICE}"/></g></g>')
    o.append("</g>")
    c.add("".join(o))


def project_panel(c, p, data, x, y, w, h, idx):
    col = [LIME, ICE, LAV, ICE][idx % 4]
    r = repo(data, p.get("repo") or p["title"]) or {}
    repo_url = r.get("url") or (f"https://github.com/{c.username}/{p['repo']}" if p.get("repo") else None)
    demo = p.get("demo") or r.get("homepage")
    out = [f'<g class="rv" style="animation-delay:{.25 + idx * .15:.2f}s">', glass(x, y, w, h, r=20, op=.03),
           border_sweep(x, y, w, h, 20, col, 10 + idx * 2, idx * 3)]
    c.add("".join(out))
    featured = idx == 0 and w > 560
    horiz = not featured and w / h > 2.4
    stack_y = y + h - 62          # chip row (rect spans stack_y-14 .. stack_y+8)
    dsz = 14 if featured else 12.5
    lh = dsz * 1.55
    tsz_max = 34 if featured else 26
    if featured:
        ax, ay, aw, ah = x + w * .52, y + 22, w * .48 - 22, h - 44
        tx, tw_ = x + 30, w * .52 - 50
        ty = y + 46
    elif horiz:
        ax, ay, aw, ah = x + 18, y + 18, min(h * 1.25, w * .4), h - 36
        tx, tw_ = ax + aw + 26, w - (aw + 26) - 54
        ty = y + 38
    else:
        tx, tw_ = x + 26, w - 52
    tsz = fit("disp", p["title"], tsz_max, tw_)
    desc = p.get("description") or ""
    if featured or horiz:
        yy = ty + 16 + tsz + (28 if featured else 24)
        lines = wrap("body", desc, dsz, tw_, max(1, int((stack_y - 26 - yy) // lh) + 1))
    else:  # vertical: lay out bottom-up so text never meets the chips, art takes what is left
        all_lines = wrap("body", desc, dsz, tw_, 99)
        k = min(3, len(all_lines)) or 1
        while True:
            yy = stack_y - 26 - (k - 1) * lh
            ty = yy - 24 - tsz - 16
            ah = ty - 28 - (y + 18)
            if ah >= 70 or k == 1:
                break
            k -= 1
        lines = wrap("body", desc, dsz, tw_, k)
        ax, ay, aw = x + 18, y + 18, w - 36
    if ah >= 44:
        art(c, p.get("art") or ["papers", "neural", "orbit", "blocks"][idx % 4], ax, ay, aw, ah, col, f"{p['title']}{idx}")
    if featured:
        fw = tw("monob", "FEATURED", 9, 1.5) + 20
        c.add(f'<rect x="{n(ax + 14)}" y="{n(ay + 14)}" width="{n(fw)}" height="20" rx="10" fill="{LIME}"/>',
              c.t(ax + 24, ay + 28, "FEATURED", "monob", 9, BG, ls=1.5))
    cat = (p.get("category") or "PROJECT").upper()
    c.add(c.t(tx, ty, cat, "monob", fit("monob", cat, 9.5, tw_, 1.6), col, ls=1.6))
    c.add(c.t(tx, ty + 16 + tsz, p["title"], "disp", tsz, SIL, ls=-.3))
    for i, line in enumerate(lines):
        c.add(c.t(tx, yy + i * lh, line, "body", dsz, SIL, op=.66))
    # stack chips
    sx = tx
    for key in p.get("stack") or []:
        ic = brand(key)
        if not ic:
            continue
        label = ic["title"]
        cwid = 30 + tw("mono", label, 9.5)
        if sx + cwid > tx + tw_ + 10:
            break
        c.add(f'<rect x="{n(sx)}" y="{n(stack_y - 14)}" width="{n(cwid)}" height="22" rx="11" fill="{SIL}" fill-opacity=".05" stroke="{SIL}" stroke-opacity=".14"/>',
              token(key, sx + 11, stack_y - 3, 7.5), c.t(sx + 22, stack_y + 1, label, "mono", 9.5, SIL, op=.8))
        sx += cwid + 6
    ly = y + h - 26
    lx = tx
    for lab, url in (("REPO", repo_url), ("LIVE", demo)):
        if not url:
            continue
        short = re.sub(r"^https?://(www\.)?", "", url).rstrip("/")
        if lab == "REPO":
            short = short.replace("github.com/", "")
        s = f"{lab} ↗ {short}"
        size = fit("mono", s, 10, tx + tw_ - lx)
        c.add(c.t(lx, ly, s, "mono", size, ICE if lab == "LIVE" else SIL, op=.9 if lab == "LIVE" else .6))
        lx += tw("mono", s, size) + 22
    c.add("</g>")


def card_projects(cfg, data):
    projects = [p for p in cfg.get("projects") or [] if p.get("title")][:4]
    k = len(projects)
    layouts = {
        1: (560, [(56, 160, 1088, 360)]),
        2: (580, [(56, 160, 664, 380), (744, 184, 400, 356)]),
        3: (640, [(56, 160, 664, 440), (744, 160, 400, 210), (744, 390, 400, 210)]),
        4: (820, [(56, 160, 664, 420), (744, 160, 400, 250), (744, 430, 400, 350), (56, 600, 664, 180)]),
    }
    h, boxes = layouts.get(k, (300, []))
    c = Card("projects", h, "Project showcase",
             "; ".join(f"{p['title']}: {p.get('description', '')}" for p in projects) or "No projects configured.")
    c.username = cfg["username"]
    frame(c, glows=[(360, 360, 380, LIME, .05), (950, 380, 320, ICE, .05)])
    header(c, "05", "DIGITAL ARCHITECTURE", "Project Showcase", right=f"{k:02d} SELECTED BUILDS")
    for i, (p, b) in enumerate(zip(projects, boxes)):
        project_panel(c, p, data, *b, i)
    if not projects:
        c.add(c.t(600, 200, "Add projects in profile/config.json", "mono", 12, MUTED, anchor="middle"))
    return c


# ----------------------------------------------------------------- 6 journey
def shape(kind, x, y, col):
    if kind == "education":
        pts = " ".join(f"{n(x + 11 * math.cos(math.radians(a)))},{n(y + 11 * math.sin(math.radians(a)))}" for a in range(30, 390, 60))
        return f'<polygon points="{pts}" fill="{BG}" stroke="{col}" stroke-width="1.8"/>'
    if kind == "project":
        return f'<rect x="{n(x - 8)}" y="{n(y - 8)}" width="16" height="16" fill="{BG}" stroke="{col}" stroke-width="1.8" transform="rotate(45 {n(x)} {n(y)})"/>'
    if kind == "hackathon":
        return f'<polygon points="{n(x)},{n(y - 11)} {n(x + 10)},{n(y + 7)} {n(x - 10)},{n(y + 7)}" fill="{BG}" stroke="{col}" stroke-width="1.8"/>'
    if kind == "now":
        return (f'<circle cx="{n(x)}" cy="{n(y)}" r="16" fill="{col}" fill-opacity=".14" class="pulse"/>'
                f'<circle cx="{n(x)}" cy="{n(y)}" r="9" fill="{col}"/>')
    return f'<circle cx="{n(x)}" cy="{n(y)}" r="9" fill="{BG}" stroke="{col}" stroke-width="1.8"/>'


def card_journey(cfg, data):
    items = []
    for it in cfg.get("journey") or []:
        e = dict(it)
        auto = e.get("auto")
        if auto == "github_join":
            d = parse_date(data.get("created_at"))
            if not d:
                continue
            e["date"] = d.isoformat()
        elif auto == "repo":
            r = repo(data, e.get("repo"))
            if not r or not r.get("created_at"):
                continue
            e["date"] = r["created_at"][:10]
        elif auto == "now":
            e["date"] = TODAY.isoformat()
            tot = (data.get("calendar") or {}).get("total")
            if tot is not None and not e.get("sub"):
                e["sub"] = f"{tot:,} contributions this year"
        if e.get("date"):
            items.append(e)
    items.sort(key=lambda e: (str(e["date"]) + "-00-00")[:10])
    c = Card("journey", 480, "Coding journey", "; ".join(f"{e['date']}: {e['title']}" for e in items))
    frame(c, glows=[(600, 300, 460, ICE, .05)])
    header(c, "06", "CODING JOURNEY", "Milestones", right="AUTO-SYNCED FROM GITHUB")
    k = len(items)
    if not k:
        c.add(c.t(600, 280, "Add milestones in profile/config.json", "mono", 12, MUTED, anchor="middle"))
        return c
    x0, x1 = 120, W - 120
    pts = []
    for i in range(k):
        x = (x0 + x1) / 2 if k == 1 else x0 + (x1 - x0) * i / (k - 1)
        pts.append((x, 296 + (14 if i % 2 == 0 else -14)))
    d = f"M56 {pts[0][1]}L{n(pts[0][0])} {n(pts[0][1])}"
    for i in range(1, k):
        (xa, ya), (xb, yb) = pts[i - 1], pts[i]
        mx = (xa + xb) / 2
        d += f"C{n(mx)} {n(ya)} {n(mx)} {n(yb)} {n(xb)} {n(yb)}"
    d += f"L{W - 56} {n(pts[-1][1])}"
    c.defs.append(f'<linearGradient id="jg" x1="0" x2="1"><stop offset="0" stop-color="{ICE}" stop-opacity=".2"/>'
                  f'<stop offset=".5" stop-color="{ICE}"/><stop offset="1" stop-color="{LIME}"/></linearGradient>')
    c.add(f'<path d="{d}" stroke="{SIL}" stroke-opacity=".1" stroke-width="6" stroke-linecap="round"/>'
          f'<path d="{d}" stroke="url(#jg)" stroke-width="2" pathLength="100" class="draw" style="animation-duration:2.6s;animation-delay:.3s"/>'
          f'<path d="{d}" stroke="{LIME}" stroke-width="2.2" pathLength="100" stroke-dasharray="3 97" class="sweep mo" style="animation-duration:5s"/>')
    cols = {"education": LAV, "github": SIL, "project": ICE, "hackathon": LIME, "achievement": LIME, "learning": LAV, "now": LIME}
    span = (x1 - x0) / max(1, k - 1) if k > 1 else 400
    lw = min(230, span - 16)
    for i, (e, (x, y)) in enumerate(zip(items, pts)):
        col = cols.get(e.get("type"), ICE)
        above = i % 2 == 1
        ds = str(e["date"])
        if len(ds) >= 10:
            dd = parse_date(ds)
            dlab = f"{dd.day} {MONTHS[dd.month - 1]} {dd.year}"
        elif len(ds) == 7:
            dlab = f"{MONTHS[int(ds[5:7]) - 1]} {ds[:4]}"
        else:
            dlab = ds
        if e.get("type") == "now":
            dlab = "TODAY"
        sub = wrap("body", e.get("sub") or "", 12, lw, 2)
        tsz = fit("disp", e["title"], 18, lw)
        delay = .5 + 2.4 * (x - 56) / (W - 112)
        if above:
            by = y - 30 - 21 * len(sub)
            txt = (c.t(x, by - 34, dlab, "monob", 10, col, anchor="middle", ls=1.2) + c.t(x, by - 10, e["title"], "disp", tsz, SIL, anchor="middle")
                   + "".join(c.t(x, by + 12 + j * 17, s, "body", 12, SIL, anchor="middle", op=.58) for j, s in enumerate(sub)))
            stem = f'<path d="M{n(x)} {n(y - 14)}V{n(y - 24)}" stroke="{col}" stroke-opacity=".5"/>'
        else:
            txt = (c.t(x, y + 42, dlab, "monob", 10, col, anchor="middle", ls=1.2) + c.t(x, y + 66, e["title"], "disp", tsz, SIL, anchor="middle")
                   + "".join(c.t(x, y + 88 + j * 17, s, "body", 12, SIL, anchor="middle", op=.58) for j, s in enumerate(sub)))
            stem = f'<path d="M{n(x)} {n(y + 14)}V{n(y + 26)}" stroke="{col}" stroke-opacity=".5"/>'
        c.add(f'<g class="rv" style="animation-delay:{delay:.2f}s">{stem}{shape(e.get("type"), x, y, col)}{txt}</g>')
    c.add(c.t(56, 450, "DATES MARKED AUTO COME FROM THE GITHUB API: ACCOUNT CREATION AND REPOSITORY LAUNCHES.", "mono", 8.5, SIL, op=.32, ls=1))
    return c


# ----------------------------------------------------------------- 7 coding platforms
PLAT = {"leetcode": ("LeetCode", "https://leetcode.com/u/{}"), "codechef": ("CodeChef", "https://www.codechef.com/users/{}"),
        "geeksforgeeks": ("GeeksforGeeks", "https://www.geeksforgeeks.org/user/{}/"),
        "hackerrank": ("HackerRank", "https://www.hackerrank.com/profile/{}")}


def plat_pattern(key, x, y, w, h, col):
    o = []
    if key == "leetcode":
        for j in range(0, int(h) + 30, 26):
            for i in range(0, int(w) + 30, 30):
                hx, hy = x + i + (15 if (j // 26) % 2 else 0), y + j
                pts = " ".join(f"{n(hx + 10 * math.cos(math.radians(a)))},{n(hy + 10 * math.sin(math.radians(a)))}" for a in range(0, 360, 60))
                o.append(f'<polygon points="{pts}" stroke="{col}" stroke-opacity=".12"/>')
    elif key == "codechef":
        for k in range(1, 9):
            s = k * 26
            o.append(f'<rect x="{n(x + w - 40 - s / 2)}" y="{n(y + 40 - s / 2)}" width="{s}" height="{s}" stroke="{col}" stroke-opacity=".16" transform="rotate(12 {n(x + w - 40)} {n(y + 40)})"/>')
    elif key == "geeksforgeeks":
        for i in range(-int(h), int(w), 16):
            o.append(f'<path d="M{n(x + i)} {n(y + h)}L{n(x + i + h)} {n(y)}" stroke="{col}" stroke-opacity=".12"/>')
    else:
        for j in range(0, int(h) + 24, 24):
            for i in range(0, int(w) + 28, 28):
                tx, ty = x + i + (14 if (j // 24) % 2 else 0), y + j
                o.append(f'<path d="M{n(tx)} {n(ty - 8)}L{n(tx + 8)} {n(ty + 6)}H{n(tx - 8)}Z" stroke="{col}" stroke-opacity=".14"/>')
    return "".join(o)


def card_platforms(cfg, data):
    plats = data.get("platforms") or {}
    c = Card("coding-platforms", 440, "Competitive programming",
             "; ".join(f"{PLAT[k][0]}: {json.dumps(v.get('stats')) if v.get('stats') else 'not linked'}" for k, v in plats.items()))
    frame(c, glows=[(600, 300, 420, LIME, .05)])
    header(c, "07", "COMPETITIVE PROGRAMMING", "Problem Solving", right="LIVE PROFILE STATS")
    tw_, gap = 260, 16
    for i, key in enumerate(PLAT):
        name, _ = PLAT[key]
        ic = brand(key)
        hexc = ic["hex"] if ic else LIME
        accent = mix(hexc, "#FFFFFF", .25) if key == "codechef" else hexc
        x, y, h = 56 + i * (tw_ + gap), 156, 236
        p = plats.get(key) or {}
        user, st = p.get("username"), p.get("stats")
        cid = c.uid("pc")
        c.defs.append(f'<clipPath id="{cid}"><rect x="{x}" y="{y}" width="{tw_}" height="{h}" rx="18"/></clipPath>')
        g = [glass(x, y, tw_, h, r=18, op=.03), f'<g clip-path="url(#{cid})">{plat_pattern(key, x, y, tw_, h, accent)}</g>']
        if user:
            g.append(border_sweep(x, y, tw_, h, 18, accent, 11, i * 2.5))
        g.append(token(key, x + 38, y + 40, 18, ring=accent))
        g.append(c.t(x + 66, y + 38, name, "disp", fit("disp", name, 17, tw_ - 86), SIL))
        g.append(c.t(x + 66, y + 55, f"@{user}" if user else "NOT LINKED YET", "mono", 9.5, MUTED if user else DIM, ls=.5))
        big, lab, rows = None, "", []
        if st:
            if key == "leetcode":
                big, lab = st.get("solved"), "PROBLEMS SOLVED"
                rows = [("EASY", st.get("easy")), ("MEDIUM", st.get("medium")), ("HARD", st.get("hard")), ("RATING", st.get("rating"))]
            elif key == "codechef":
                big, lab = st.get("rating"), "RATING"
                rows = [("STARS", f"{st['stars']}★" if st.get("stars") else None), ("HIGHEST", st.get("highest"))]
            elif key == "geeksforgeeks":
                big, lab = st.get("solved"), "PROBLEMS SOLVED"
                rows = [("CODING SCORE", st.get("score"))]
            else:
                big, lab = st.get("badges"), "BADGES"
                rows = [("TOTAL STARS", st.get("stars"))]
        g.append(odometer(c, x + 24, y + 128, big if big is not None else "—", "disp", 44, SIL if st else DIM, "start", .5 + i * .1))
        g.append(c.t(x + 24, y + 150, lab or ("ADD USERNAME IN CONFIG" if not user else "STATS UNAVAILABLE"), "mono", 9, accent if st else DIM, ls=1.2))
        for j, (rl, rv) in enumerate(rows[:4]):
            ry = y + 178 + j * 0
            rx = x + 24 + j * ((tw_ - 48) / max(1, len(rows[:4])))
            g.append(c.t(rx, y + 190, rl, "mono", 8.5, MUTED, ls=1) + c.t(rx, y + 210, rv if isinstance(rv, str) else fmt(rv), "bodyb", 13, SIL))
        if not rows:
            g.append(f'<path d="M{x + 24} {y + 196}H{x + tw_ - 24}" stroke="{SIL}" stroke-opacity=".1" stroke-dasharray="2 4"/>')
        c.add(f'<g class="rv" style="animation-delay:{.25 + i * .12:.2f}s">{"".join(g)}</g>')
    return c


# ----------------------------------------------------------------- 8 achievements
TIERS = {"default": (LIME, "BASE"), "bronze": ("#E0A06A", "BRONZE"), "silver": (SIL, "SILVER"), "gold": ("#FFD66B", "GOLD")}


def emblem_glyph(name, cx, cy, col):
    key = name.lower()
    if "shark" in key:
        return f'<path d="M{n(cx - 14)} {n(cy + 8)}Q{n(cx)} {n(cy + 2)} {n(cx + 14)} {n(cy + 8)}M{n(cx - 4)} {n(cy + 5)}L{n(cx + 2)} {n(cy - 12)}L{n(cx + 8)} {n(cy + 5)}" stroke="{col}" stroke-width="2" stroke-linejoin="round"/>'
    if "yolo" in key or "quick" in key:
        return f'<path d="M{n(cx + 3)} {n(cy - 14)}L{n(cx - 7)} {n(cy + 2)}H{n(cx + 1)}L{n(cx - 3)} {n(cy + 14)}L{n(cx + 8)} {n(cy - 3)}H{n(cx)}Z" stroke="{col}" stroke-width="1.8" stroke-linejoin="round"/>'
    if "star" in key:
        pts = " ".join(f"{n(cx + (13 if k % 2 == 0 else 5.5) * math.cos(math.radians(-90 + k * 36)))},{n(cy + (13 if k % 2 == 0 else 5.5) * math.sin(math.radians(-90 + k * 36)))}" for k in range(10))
        return f'<polygon points="{pts}" stroke="{col}" stroke-width="1.8" stroke-linejoin="round"/>'
    if "pair" in key:
        return f'<circle cx="{n(cx - 5)}" cy="{n(cy)}" r="9" stroke="{col}" stroke-width="1.8"/><circle cx="{n(cx + 5)}" cy="{n(cy)}" r="9" stroke="{col}" stroke-width="1.8"/>'
    if "galaxy" in key:
        return f'<ellipse cx="{n(cx)}" cy="{n(cy)}" rx="14" ry="6" stroke="{col}" stroke-width="1.6" transform="rotate(-25 {n(cx)} {n(cy)})"/><circle cx="{n(cx)}" cy="{n(cy)}" r="4.5" fill="{col}"/>'
    return f'<rect x="{n(cx - 8)}" y="{n(cy - 8)}" width="16" height="16" stroke="{col}" stroke-width="1.8" transform="rotate(45 {n(cx)} {n(cy)})"/>'


def card_achievements(cfg, data):
    ach = data.get("achievements")
    earned = bool(ach)
    shown = ach if earned else [{"name": nm, "tier": "default", "count": 0, "locked": True} for nm in LOCKED]
    c = Card("achievements", 400, "GitHub achievements",
             ("Earned: " + ", ".join(a["name"] for a in ach)) if earned else "No public achievements fetched yet.")
    frame(c, glows=[(600, 260, 420, LIME, .05)])
    note = (f"{len(ach)} EARNED ON GITHUB" if earned else "NOT FETCHED YET · SYNCS IN GITHUB ACTIONS" if ach is None
            else "NONE YET · NEXT TO UNLOCK")
    header(c, "08", "GITHUB ACHIEVEMENTS", "Emblems", right=note)
    shown = shown[:6]
    k = len(shown)
    ew = min(200, (W - 112 - (k - 1) * 18) / max(1, k))
    x0 = (W - (k * ew + (k - 1) * 18)) / 2
    for i, a in enumerate(shown):
        locked = a.get("locked")
        col, tier = TIERS.get(a.get("tier", "default"), TIERS["default"])
        if locked:
            col = DIM
        cx, cy = x0 + i * (ew + 18) + ew / 2, 210
        sides = [6, 8, 6, 5, 8, 6][i % 6]
        rot = -90 if sides != 8 else -67.5
        pts = " ".join(f"{n(cx + 40 * math.cos(math.radians(rot + j * 360 / sides)))},{n(cy + 40 * math.sin(math.radians(rot + j * 360 / sides)))}" for j in range(sides))
        pts2 = " ".join(f"{n(cx + 31 * math.cos(math.radians(rot + j * 360 / sides)))},{n(cy + 31 * math.sin(math.radians(rot + j * 360 / sides)))}" for j in range(sides))
        g = [f'<polygon points="{pts}" fill="{col}" fill-opacity=".06" stroke="{col}" stroke-opacity="{.35 if locked else .5}"'
             + (' stroke-dasharray="4 4"' if locked else "") + "/>",
             f'<polygon points="{pts2}" fill="{BG}" stroke="{col}" stroke-opacity=".3"/>']
        if not locked:
            g.append(f'<polygon points="{pts}" pathLength="100" stroke="{col}" stroke-width="2" stroke-dasharray="14 86" class="sweep" '
                     f'style="animation-duration:{6 + i % 3}s;animation-delay:{-i * 1.4:.1f}s"/>')
        g.append(emblem_glyph(a["name"], cx, cy, col))
        g.append(c.t(cx, cy + 70, a["name"], "disp", fit("disp", a["name"], 15, ew - 10), SIL if not locked else MUTED, anchor="middle"))
        desc = wrap("body", ACH_DESC.get(a["name"], "Unlocked on GitHub."), 11, ew - 16, 2)
        g.extend(c.t(cx, cy + 90 + j * 15, s, "body", 11, SIL, anchor="middle", op=.5) for j, s in enumerate(desc))
        tlab = "LOCKED" if locked else (f"{tier} · x{a['count']}" if a.get("count", 1) > 1 else tier)
        g.append(c.t(cx, cy - 54, tlab, "monob", 9, col if not locked else DIM, anchor="middle", ls=1.4))
        c.add(f'<g class="rv" style="animation-delay:{.3 + i * .1:.2f}s">{"".join(g)}</g>')
    return c


# ----------------------------------------------------------------- 9 contact + footer
LINKS = [("github", "GitHub", "brand"), ("linkedin", "LinkedIn", "custom"), ("email", "Email", "mail"),
         ("leetcode", "LeetCode", "brand"), ("codechef", "CodeChef", "brand"), ("hackerrank", "HackerRank", "brand"),
         ("portfolio", "Portfolio", "globe")]
LINKEDIN_D = "M6.94 5a2 2 0 1 1-4-.002 2 2 0 0 1 4 .002zM7 8.48H3V21h4V8.48zm6.32 0H9.34V21h3.94v-6.57c0-3.66 4.77-4 4.77 0V21H22v-7.93c0-6.17-7.06-5.94-8.72-2.91l.04-1.68z"


def link_icon(key, cx, cy, size, col):
    if key == "email":
        return custom_icon("mail", cx, cy, size, col)
    if key == "portfolio":
        return custom_icon("globe", cx, cy, size, col)
    if key == "linkedin":
        s = size / 24
        return f'<path d="{LINKEDIN_D}" fill="{col}" transform="translate({n(cx - size / 2)} {n(cy - size / 2)}) scale({n(s)})"/>'
    return logo(key, cx, cy, size, col)


def link_handle(key, url):
    u = re.sub(r"^(https?://|mailto:)(www\.)?", "", url).rstrip("/")
    return u.split("/")[-1] if key not in ("email", "portfolio") else u


def card_contact(cfg, data, avatar):
    links = {k: v for k, v in (cfg.get("links") or {}).items() if v}
    c = Card("contact", 380, "Connect", "Links: " + ", ".join(f"{k} {v}" for k, v in links.items()))
    frame(c, glows=[(600, 250, 360, LIME, .06)])
    header(c, "09", "DEVELOPER NETWORK", "Connect", right=f"{len(links):02d} OPEN CHANNELS")
    cx, cy = 600, 250
    nodes = []
    for i, (key, label, _) in enumerate(LINKS):
        a_ = math.radians(180 + 180 * (i + .5) / len(LINKS))
        nodes.append((key, label, cx + 330 * math.cos(a_) * 1.25, cy + 120 * math.sin(a_) + 50))
    for i, (key, label, x, y) in enumerate(nodes):
        on = key in links
        mid = ((cx + x) / 2, min(cy, y) - 24)
        pth = f"M{cx} {cy}Q{n(mid[0])} {n(mid[1])} {n(x)} {n(y)}"
        c.add(f'<path d="{pth}" stroke="{SIL}" stroke-opacity="{.16 if on else .06}"' + ("" if on else ' stroke-dasharray="2 5"') + "/>")
        if on:
            c.add(f'<path d="{pth}" pathLength="100" stroke="{LIME}" stroke-width="1.6" stroke-dasharray="6 94" class="sweep" '
                  f'style="animation-duration:3.2s;animation-delay:{-i * .5:.1f}s"/>')
        g = (f'<circle cx="{n(x)}" cy="{n(y)}" r="22" fill="{BG}" stroke="{LIME if on else SIL}" stroke-opacity="{.7 if on else .12}"/>'
             + (link_icon(key, x, y, 18, SIL) if on else f'<circle cx="{n(x)}" cy="{n(y)}" r="2" fill="{SIL}" fill-opacity=".25"/>'))
        if on:
            g += c.t(x, y - 32, label.upper(), "monob", 9, SIL, anchor="middle", ls=1.3, op=.8)
        c.add(f'<g class="rv" style="animation-delay:{.3 + i * .08:.2f}s">{g}</g>')
    if avatar:
        c.defs.append(f'<clipPath id="cav"><circle cx="{cx}" cy="{cy}" r="34"/></clipPath>')
        c.add(f'<image href="{avatar}" x="{cx - 34}" y="{cy - 34}" width="68" height="68" clip-path="url(#cav)" preserveAspectRatio="xMidYMid slice"/>')
    else:
        c.add(f'<circle cx="{cx}" cy="{cy}" r="34" fill="{LIME}" fill-opacity=".12"/>',
              c.t(cx, cy + 9, "".join(w[0] for w in cfg["name"].split()[:2]), "disp", 26, LIME, anchor="middle"))
    c.add(f'<circle cx="{cx}" cy="{cy}" r="38" stroke="{LIME}" stroke-width="1.5"/>'
          f'<g transform="translate({cx} {cy})"><g class="fb spin" style="animation-duration:20s"><circle r="50" stroke="none"/>'
          f'<circle r="48" stroke="{ICE}" stroke-opacity=".5" stroke-dasharray="3 9"/></g></g>')
    c.add(c.t(cx, 350, "TAP A CHANNEL BELOW", "mono", 9, SIL, anchor="middle", op=.4, ls=2))
    return c


def card_pill(key, label, url):
    handle = link_handle(key, url)
    tw1 = tw("bodyb", label, 14)
    tw2 = tw("mono", handle, 10.5)
    w = int(66 + max(tw1, tw2) + 26)
    c = Card(f"link-{key}", 60, f"{label}: {handle}", f"{label} link")
    c.w = w
    c.defs.append(f'<linearGradient id="ul" x1="0" x2="1"><stop offset="0" stop-color="{LIME}" stop-opacity="0"/>'
                  f'<stop offset=".5" stop-color="{LIME}"/><stop offset="1" stop-color="{LIME}" stop-opacity="0"/></linearGradient>')
    c.css.append(".ul{animation:ul 4s ease-in-out infinite}@keyframes ul{0%{transform:translateX(-60%)}100%{transform:translateX(60%)}}")
    hexpts = " ".join(f"{n(30 + 15 * math.cos(math.radians(a)))},{n(30 + 15 * math.sin(math.radians(a)))}" for a in range(30, 390, 60))
    c.add(f'<rect x=".5" y=".5" width="{w - 1}" height="59" rx="29.5" fill="{BG}" stroke="{SIL}" stroke-opacity=".16"/>',
          f'<polygon points="{hexpts}" fill="{LIME}" fill-opacity=".1" stroke="{LIME}" stroke-opacity=".7"/>',
          link_icon(key, 30, 30, 15, SIL),
          c.t(58, 27, label, "bodyb", 14, SIL), c.t(58, 44, handle, "mono", 10.5, MUTED),
          f'<clipPath id="pc"><rect x="20" y="55" width="{w - 40}" height="3"/></clipPath>'
          f'<g clip-path="url(#pc)"><rect x="20" y="56" width="{w - 40}" height="1.5" fill="url(#ul)" class="fb ul"/></g>')
    return c


def card_footer(cfg):
    c = Card("footer", 230, "Engineering ideas into reality", f"Footer for {cfg['name']}'s profile.")
    frame(c, glows=[(600, 230, 420, LIME, .08)])
    msg = "ENGINEERING IDEAS INTO REALITY."
    size = fit("disp", msg, 50, W - 160, ls=1)
    total = tw("disp", msg, size, 1)
    x = (W - total) / 2
    for i, ch in enumerate(msg):
        wch = tw("disp", ch, size)
        if ch != " ":
            col = LIME if ch == "." else SIL
            c.add(c.t(x, 112, ch, "disp", size, col, cls="rv", style=f"animation-delay:{.2 + i * .035:.3f}s"))
        x += wch + 1
    for k in range(-9, 10):
        c.add(f'<path d="M600 150L{600 + k * 120} 230" stroke="{SIL}" stroke-opacity=".06"/>')
    for k, yy in enumerate((160, 172, 188, 210)):
        c.add(f'<path d="M0 {yy}H{W}" stroke="{SIL}" stroke-opacity="{.03 + k * .015:.3f}"/>')
    c.add(f'<rect x="{n((W - total) / 2)}" y="134" width="{n(total)}" height="1.5" fill="{SIL}" fill-opacity=".12"/>'
          f'<rect x="{n((W - total) / 2)}" y="134" width="{n(total)}" height="1.5" fill="{LIME}" pathLength="100" class="fb" '
          f'style="transform-origin:left center;animation:grow 2.4s cubic-bezier(.4,0,.2,1) 1.4s backwards"/>')
    c.add(c.t(600, 196, f"© {TODAY.year} {cfg['name'].upper()} · GENERATED BY PROFILE/RENDER.PY", "mono", 9.5, SIL,
              anchor="middle", op=.38, ls=2))
    return c


# ----------------------------------------------------------------- README
def readme(cfg, data, written):
    u = cfg["username"]

    def img(name, alt):
        return (f'<p align="center"><img src="./profile/cards/{name}.svg" width="100%" alt="{esc(alt)}"/></p>\n'
                if name in written else "")

    cal = data.get("calendar") or {}
    out = ["<!-- Generated by profile/render.py. Edit profile/config.json instead; this file is overwritten. -->\n",
           img("hero", f"{cfg['name']}: {', '.join(cfg['roles'])}"),
           img("analytics", f"{fmt(cal.get('total'))} contributions in the last year, {fmt(data.get('commits'))} commits"),
           img("technologies", "Tech ecosystem"),
           img("contributions", f"{fmt(cal.get('total'))} contributions, 3D terrain"),
           img("projects", "Project showcase")]
    plinks = []
    for p in cfg.get("projects") or []:
        r = repo(data, p.get("repo") or "") or {}
        url = r.get("url") or (f"https://github.com/{u}/{p['repo']}" if p.get("repo") else None)
        demo = p.get("demo") or r.get("homepage")
        bits = ([f'<a href="{esc(url)}">repo</a>'] if url else []) + ([f'<a href="{esc(demo)}">live demo</a>'] if demo else [])
        if bits:
            plinks.append(f"<b>{esc(p['title'])}</b> \u2014 " + " \u00b7 ".join(bits))
    if plinks:
        out.append('<p align="center"><sub>' + " &nbsp;|&nbsp; ".join(plinks) + "</sub></p>\n")
    out.append(img("journey", "Coding journey timeline"))
    if "coding-platforms" in written:
        out.append(img("coding-platforms", "Competitive programming stats"))
    out.append(img("achievements", "GitHub achievements"))
    out.append(img("contact", "Connect"))
    pills = []
    for key, label, _ in LINKS:
        url = (cfg.get("links") or {}).get(key)
        if url and f"link-{key}" in written:
            href = f"mailto:{url}" if key == "email" and not url.startswith("mailto:") else url
            pills.append(f'<a href="{esc(href)}"><img src="./profile/cards/link-{key}.svg" height="52" alt="{esc(label)}"/></a>')
    if pills:
        out.append('<p align="center">\n  ' + "\n  ".join(pills) + "\n</p>\n")
    out.append(img("footer", "Engineering ideas into reality"))
    return "\n".join(x for x in out if x)


# ----------------------------------------------------------------- main
def load_avatar(cfg, data):
    if cfg.get("avatar_source", "github") == "github" and data.get("avatar_url"):
        raw, ctype = http(data["avatar_url"])
        if raw:
            mime = "image/png" if "png" in ctype else "image/jpeg"
            return f"data:{mime};base64," + base64.b64encode(raw).decode()
    p = ROOT / "assets" / "avatar.jpg"
    if p.exists():
        return "data:image/jpeg;base64," + base64.b64encode(p.read_bytes()).decode()
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", help="render from a saved data JSON instead of the GitHub API")
    ap.add_argument("--save-data", help="write the fetched data JSON here")
    ap.add_argument("--out", default=str(CARDS))
    ap.add_argument("--readme", default=str(REPO / "README.md"))
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    a = ap.parse_args()
    cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    token = os.environ.get("GITHUB_TOKEN")
    if a.data:
        data = json.loads(Path(a.data).read_text(encoding="utf-8"))
        data.setdefault("source", "file")
    elif token:
        try:
            data = fetch_github(cfg["username"], token)
        except Exception as e:
            sys.exit(f"GitHub API unavailable ({e}). Keeping the existing cards.")
    else:
        print("No GITHUB_TOKEN and no --data: rendering layout with empty data.", file=sys.stderr)
        data = empty_data(cfg["username"])
    data = normalise(data)
    plats = {}
    for key, pc in (cfg.get("platforms") or {}).items():
        user = (pc or {}).get("username")
        if not user or key not in PLAT:
            continue
        cached = ((data.get("platforms") or {}).get(key) or {}).get("stats")
        stats = cached or (fetch_platform(key, user) if not a.data else None) or pc.get("manual")
        plats[key] = {"username": user, "stats": stats}
    data["platforms"] = {k: plats.get(k, {"username": None, "stats": None}) for k in PLAT}
    if a.save_data:
        Path(a.save_data).write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    avatar = load_avatar(cfg, data)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cards = [card_hero(cfg, data, avatar), card_analytics(cfg, data), card_tech(cfg, data), card_contrib(cfg, data),
             card_projects(cfg, data), card_journey(cfg, data)]
    if plats or os.environ.get("SHOW_ALL") == "1":
        cards.append(card_platforms(cfg, data))
    cards += [card_achievements(cfg, data), card_contact(cfg, data, avatar)]
    for key, label, _ in LINKS:
        url = (cfg.get("links") or {}).get(key)
        if url:
            cards.append(card_pill(key, label, url))
    cards.append(card_footer(cfg))
    written = set()
    for c in cards:
        (out / f"{c.name}.svg").write_text(c.svg(), encoding="utf-8")
        written.add(c.name)
    for old in out.glob("*.svg"):  # drop cards that are no longer generated (e.g. removed links)
        if old.stem not in written:
            old.unlink()
    Path(a.readme).write_text(readme(cfg, data, written), encoding="utf-8")
    fonts = ", ".join(f"{k}={f.source or 'system'}" for k, f in sorted(FONTS.items()))
    print(f"Rendered {len(written)} cards to {out} ({'STATIC' if STATIC else 'animated'}; fonts: {fonts})")


if __name__ == "__main__":
    main()
