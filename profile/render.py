#!/usr/bin/env python3
"""Render portable GitHub profile cards. Requires fonttools and pillow."""

from __future__ import annotations

import base64
import copy
import datetime as dt
import html
import io
import json
import math
import os
from pathlib import Path
import random
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from html.parser import HTMLParser

from fontTools import subset
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
OUT = Path(os.environ.get("OUTPUT_DIR", ROOT / "cards"))
CONFIG = json.loads((ROOT / "config.json").read_text())
ICONS = json.loads((ROOT / "icons.json").read_text())
STATIC = os.environ.get("STATIC") == "1"
TODAY = dt.date.fromisoformat(os.environ.get("PROFILE_DATE", dt.date.today().isoformat()))
BG, BORDER, INK, MUTED = "#0F1012", "#26292E", "#F3EEE6", "#A29C94"
ORANGE, BUTTER, SAGE, BLUSH = "#FF8A3D", "#FFD45C", "#8FD694", "#FF9EB1"
ACCENTS = [ORANGE, BLUSH, SAGE, BUTTER]
HEAT = ["#1C1E22", "#2E4429", "#4C7A38", SAGE, BUTTER, ORANGE]
WARNINGS: list[str] = []
FONTS = {}
for _family, _weights in [("bricolage-grotesque", [500, 700, 800]), ("fragment-mono", [400])]:
    for _weight in _weights:
        FONTS[(_family, _weight)] = TTFont(ROOT / "fonts" / f"{_family}-latin-{_weight}-normal.woff")


def esc(value):
    return html.escape(str(value), quote=True)


def warn(message):
    WARNINGS.append(message)
    print(f"WARNING: {message}", file=sys.stderr)


def fetch(url, token=None, payload=None):
    headers = {"User-Agent": "profile-cards/1.0", "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode() if payload is not None else None, headers=headers
    )
    with urllib.request.urlopen(request, timeout=35) as response:
        return response.read()


def query_api(query, variables):
    result = json.loads(fetch("https://api.github.com/graphql", os.environ["GITHUB_TOKEN"],
                              {"query": query, "variables": variables}))
    if result.get("errors"):
        raise ValueError("; ".join(error["message"] for error in result["errors"]))
    return result["data"]["user"]


def sample_data():
    rng = random.Random(42)
    start = TODAY - dt.timedelta(days=364)
    days = [{"date": (start + dt.timedelta(days=i)).isoformat(),
             "contributionCount": rng.choices([0, 1, 3, 5, 9, 15, 23], [4, 3, 3, 2, 2, 1, 1])[0]}
            for i in range(365)]
    return {
        "sample": True, "days": days, "commits": 1842, "prs": 146, "issues": 83,
        "stars": 240, "followers": 131, "repos": 161, "contributed": 24,
        "created": "2013-11-23", "languages": {"JavaScript": 46000, "TypeScript": 31000,
                                             "HTML": 11000, "CSS": 7000, "Python": 5000},
        "total": sum(d["contributionCount"] for d in days),
        "name": CONFIG["name"],
    }


def github_data():
    if os.environ.get("SAMPLE") == "1" or not os.environ.get("GITHUB_TOKEN"):
        if os.environ.get("SAMPLE") == "1":
            warn("GitHub metrics use clearly labelled SAMPLE DATA (SAMPLE=1).")
            return sample_data()
        warn("GITHUB_TOKEN missing. Omitting unavailable GitHub metrics.")
        return None
    query = """
    query($login:String!, $from:DateTime!, $to:DateTime!) {
      user(login:$login) {
        name createdAt followers { totalCount }
        repositories(ownerAffiliations:OWNER, privacy:PUBLIC) { totalCount }
        pullRequests { totalCount } issues { totalCount }
        repositoriesContributedTo(contributionTypes:[COMMIT,PULL_REQUEST,ISSUE,REPOSITORY]) { totalCount }
        contributionsCollection(from:$from,to:$to) {
          totalCommitContributions restrictedContributionsCount
          contributionCalendar { totalContributions weeks { contributionDays { date contributionCount } } }
        }
      }
    }"""
    try:
        start = TODAY - dt.timedelta(days=364)
        user = query_api(query, {"login": CONFIG["username"], "from": f"{start}T00:00:00Z",
                                "to": f"{TODAY}T23:59:59Z"})
        if not user:
            raise ValueError("GitHub user was not found")
        languages = defaultdict(int)
        stars = 0
        cursor = None
        while True:
            page = query_api("""
            query($login:String!, $cursor:String) {
              user(login:$login) {
                repositories(first:100, after:$cursor, ownerAffiliations:OWNER,
                             privacy:PUBLIC, isFork:false, orderBy:{field:NAME,direction:ASC}) {
                  pageInfo { hasNextPage endCursor }
                  nodes { stargazerCount languages(first:100) {
                    totalCount edges { size node { name } }
                  } }
                }
              }
            }""", {"login": CONFIG["username"], "cursor": cursor})["repositories"]
            for repo in page["nodes"]:
                stars += repo["stargazerCount"]
                if repo["languages"]["totalCount"] > len(repo["languages"]["edges"]):
                    raise ValueError("A repository has >100 languages; refusing truncated byte totals")
                for language in repo["languages"]["edges"]:
                    languages[language["node"]["name"]] += language["size"]
            if not page["pageInfo"]["hasNextPage"]:
                break
            cursor = page["pageInfo"]["endCursor"]
        collection = user["contributionsCollection"]
        calendar = collection["contributionCalendar"]
        return {
            "sample": False,
            "days": [day for week in calendar["weeks"] for day in week["contributionDays"]],
            "commits": collection["totalCommitContributions"],
            "prs": user["pullRequests"]["totalCount"], "issues": user["issues"]["totalCount"],
            "stars": stars, "followers": user["followers"]["totalCount"],
            "repos": user["repositories"]["totalCount"],
            "contributed": user["repositoriesContributedTo"]["totalCount"],
            "created": user["createdAt"][:10], "languages": dict(languages),
            "total": calendar["totalContributions"], "name": user["name"] or CONFIG["name"],
        }
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as error:
        warn(f"GitHub GraphQL unavailable: {error}. Omitting unavailable GitHub metrics.")
        return None


class AchievementParser(HTMLParser):
    """GitHub serves achievement names and tiers on the badge image alt text."""

    def __init__(self):
        super().__init__()
        self.badges = {}
        self.current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and "achievement=" in attrs.get("href", ""):
            self.current = attrs["href"].split("achievement=")[-1].split("&")[0]
        if tag == "img" and "achievement-badge" in attrs.get("class", ""):
            alt = re.sub(r"^Achievement:\s*", "", attrs.get("alt", ""))
            if not alt:
                return
            self.current = re.sub(r"[^a-z0-9]+", "-", alt.lower()).strip("-")
            tier = re.search(r"(?:x|Tier )(\d+)", alt, re.I)
            self.badges[self.current] = {"name": re.sub(r"\s*x\d+", "", alt).strip(),
                                         "tier": int(tier.group(1)) if tier else 1}
        if self.current and "achievement-tier-label" in attrs.get("class", ""):
            self.in_tier = True

    def handle_data(self, data):
        if getattr(self, "in_tier", False):
            tier = re.search(r"x(\d+)", data)
            if tier and self.current in self.badges:
                self.badges[self.current]["tier"] = int(tier.group(1))

    def handle_endtag(self, tag):
        if tag == "a":
            self.current = None
        if tag == "span":
            self.in_tier = False


def achievements():
    if os.environ.get("SAMPLE") != "1":
        try:
            parser = AchievementParser()
            parser.feed(fetch(f"https://github.com/{CONFIG['username']}?tab=achievements").decode())
            if parser.badges:
                return list(parser.badges.values()), False
            raise ValueError("no public achievement badges could be parsed")
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            warn(f"Achievements unavailable: {error}. Omitting the achievement card.")
            return [], False
    return [{"name": name, "tier": tier} for name, tier in
            [("Pull Shark", 2), ("YOLO", 1), ("Quickdraw", 1), ("Galaxy Brain", 2),
             ("Pair Extraordinaire", 3), ("Starstruck", 2)]], True


def avatar():
    if os.environ.get("SAMPLE") != "1":
        try:
            image = Image.open(io.BytesIO(fetch(
                f"https://avatars.githubusercontent.com/{CONFIG['username']}?s=512"))).convert("RGB")
            return image.resize((420, 420)), False
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            warn(f"Avatar unavailable: {error}. Omitting the photo.")
            return None, False
    image = Image.new("RGB", (420, 420), "#2E4429")
    draw = ImageDraw.Draw(image)
    draw.ellipse((70, 45, 350, 325), fill="#FF8A3D")
    draw.ellipse((130, 105, 290, 265), fill="#FFD45C")
    draw.rectangle((0, 320, 420, 420), fill="#4C7A38")
    return image, True


def image_uri(image):
    stream = io.BytesIO()
    image.save(stream, format="JPEG", quality=86)
    return "data:image/jpeg;base64," + base64.b64encode(stream.getvalue()).decode()


def text_width(text, size=16, mono=False, weight=500):
    font = FONTS[("fragment-mono", 400) if mono else ("bricolage-grotesque", weight)]
    cmap, metrics = font.getBestCmap(), font["hmtx"].metrics
    missing = {c for c in text if ord(c) not in cmap}
    if missing:
        raise ValueError(f"Font has no glyphs for {missing!r}")
    return sum(metrics[cmap[ord(c)]][0] for c in text) * size / font["head"].unitsPerEm


def wrap(text, width, size=18, mono=False, weight=500):
    lines, line = [], ""
    for word in text.split():
        candidate = f"{line} {word}".strip()
        if text_width(candidate, size, mono, weight) > width and line:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    return lines


BASE_CSS = """
text{font-kerning:none;font-variant-ligatures:none;text-rendering:geometricPrecision}
.smil-still{display:none}
"""
ANIM_CSS = """
@keyframes spin{to{transform:rotate(360deg)}}
@keyframes float{0%,100%{transform:translateY(0)}50%{transform:translateY(-7px)}}
@keyframes reveal{0%{opacity:0;transform:translateY(16px)}12%,88%{opacity:1;transform:translateY(0)}100%{opacity:0;transform:translateY(-8px)}}
@keyframes grow{0%,8%{transform:scaleY(0)}28%,90%,100%{transform:scaleY(1)}}
@keyframes shine{0%,30%{transform:translateX(-1500px)}75%,100%{transform:translateX(1500px)}}
@keyframes flip{0%,35%,100%{transform:scaleX(1)}50%{transform:scaleX(-1)}65%{transform:scaleX(1)}}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.35}}
.float{animation:float 5s ease-in-out infinite}
.spin{animation:spin 14s linear infinite;transform-box:fill-box;transform-origin:center}
.flip{animation:flip 6s ease-in-out infinite;transform-box:fill-box;transform-origin:center}
.pulse{animation:pulse 2.4s ease-in-out infinite}
.sweep{animation:shine 8s ease-in-out infinite}
.grow{animation:grow 9s cubic-bezier(.2,.8,.2,1) infinite;transform-box:fill-box;transform-origin:center bottom}
"""
REDUCED_CSS = """
@media(prefers-reduced-motion:reduce){
  *,*::before,*::after{animation:none!important;transition:none!important}
  .smil-motion{display:none!important}.smil-still{display:inline!important}
}
"""


class Card:
    def __init__(self, filename, height, title, width=1280, solid=None):
        self.filename, self.width, self.height, self.title = filename, width, height, title
        self.body, self.css = [], []
        self.solid = solid
        self.defs = [f"""
        <linearGradient id="warm"><stop stop-color="{ORANGE}"/><stop offset=".5" stop-color="{BUTTER}"/><stop offset="1" stop-color="{SAGE}"/></linearGradient>
        <radialGradient id="ball" cx=".32" cy=".2" r=".8"><stop stop-color="#FFFFFF"/><stop offset=".45" stop-color="#F3EEE6"/><stop offset=".8" stop-color="#D1C8BA"/><stop offset="1" stop-color="#B7AD9E"/></radialGradient>
        <radialGradient id="rim"><stop offset=".65" stop-color="#5F574A" stop-opacity="0"/><stop offset="1" stop-color="#5F574A" stop-opacity=".35"/></radialGradient>
        <linearGradient id="gold"><stop stop-color="#8B581E"/><stop offset=".25" stop-color="#FFD45C"/><stop offset=".48" stop-color="#FFF1A8"/><stop offset=".7" stop-color="#C58D31"/><stop offset="1" stop-color="#FFD45C"/></linearGradient>
        <linearGradient id="shine"><stop stop-color="white" stop-opacity="0"/><stop offset=".5" stop-color="white" stop-opacity=".22"/><stop offset="1" stop-color="white" stop-opacity="0"/></linearGradient>
        <filter id="shadow" x="-.5" y="-.5" width="2" height="2"><feDropShadow dx="0" dy="7" stdDeviation="7" flood-opacity=".35"/></filter>
        <filter id="glow" x="-.5" y="-2" width="2" height="5"><feGaussianBlur stdDeviation="2.5" result="blur"/><feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
        <clipPath id="card-clip"><rect width="{width}" height="{height}" rx="18"/></clipPath>
        """]

    def add(self, svg):
        self.body.append(svg)
        return svg

    def text(self, x, y, value, size=18, fill=INK, weight=500, mono=False, anchor="start", extra=""):
        family, weight = ("fragment-mono", 400) if mono else ("bricolage-grotesque", weight)
        return (f'<text xml:space="preserve" x="{x}" y="{y}" fill="{fill}" font-family="{family}" font-size="{size}" '
                f'font-weight="{weight}" text-anchor="{anchor}" {extra}>{esc(value)}</text>')

    def lines(self, x, y, value, width, size=18, fill=INK, line_height=None, weight=500):
        return "".join(self.text(x, y+i*(line_height or size*1.45), line, size, fill, weight)
                       for i, line in enumerate(wrap(value, width, size, weight=weight)))

    def heading(self, number, title, note=""):
        self.add(self.text(38, 36, f"{number} / {note}".upper(), 11, ORANGE, mono=True))
        self.add(self.text(38, 79, title, 34, weight=800))

    def label(self, value):
        self.add(self.text(self.width-38, 34, value, 10, BUTTER, mono=True, anchor="end"))

    def motion(self, animated, still):
        return still if STATIC else f'<g class="smil-motion">{animated}</g><g class="smil-still">{still}</g>'

    def save(self):
        body = "".join(self.body)
        used = defaultdict(set)
        for node in ET.fromstring(f"<g>{body}</g>").iter("text"):
            used[(node.attrib["font-family"], int(node.attrib["font-weight"]))].update(
                "".join(node.itertext()))
        font_css = []
        for (family, weight), chars in used.items():
            font = copy.deepcopy(FONTS[(family, weight)])
            sub = subset.Subsetter(options=subset.Options(
                layout_features=[], bidi_closure=False, recalc_timestamp=False))
            sub.populate(text="".join(sorted(chars)))
            sub.subset(font)
            font.flavor = "woff"
            stream = io.BytesIO()
            font.save(stream, reorderTables=True)
            encoded = base64.b64encode(stream.getvalue()).decode()
            font_css.append(f"@font-face{{font-family:{family};font-weight:{weight};src:url(data:font/woff;base64,{encoded}) format('woff')}}")
        css = "".join(font_css) + BASE_CSS
        if not STATIC:
            css += ANIM_CSS + "".join(self.css) + REDUCED_CSS
        else:
            css += ".smil-still{display:inline}"
        css = "\n".join(line.rstrip() for line in css.splitlines())
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}" height="{self.height}" '
               f'viewBox="0 0 {self.width} {self.height}" role="img" aria-labelledby="title desc">'
               f'<title id="title">{esc(self.title)}</title>'
               f'<desc id="desc">{esc("Static, reduced-motion alternative available. " + self.title)}</desc>'
               f'<defs>{"".join(self.defs)}</defs><style>{esc(css)}</style>'
               f'<g clip-path="url(#card-clip)"><rect x=".5" y=".5" width="{self.width-1}" '
               f'height="{self.height-1}" rx="18" fill="{self.solid or BG}" stroke="{BORDER}"/>'
               f'{body}</g></svg>\n')
        ET.fromstring(svg)
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / self.filename).write_text(svg)


def logo(slug, x, y, size=24, color=None):
    if slug == "agenticai":
        return (f'<g transform="translate({x} {y}) scale({size/24})" fill="none" stroke="{color or "#38633A"}" stroke-width="1.7">'
                '<path d="m5 5 7 7 7-7m-7 7-7 7m7-7 7 7"/><circle cx="12" cy="12" r="3.2"/>'
                '<circle cx="4" cy="4" r="2"/><circle cx="20" cy="4" r="2"/>'
                '<circle cx="4" cy="20" r="2"/><circle cx="20" cy="20" r="2"/></g>')
    icon = ICONS[slug]
    color = color or "#" + icon["hex"]
    # Preserve brand hue, but reduce luminance for legibility on cream spheres.
    rgb = [int(color.lstrip("#")[i:i+2], 16) for i in (0, 2, 4)]
    if sum(c*w for c, w in zip(rgb, [.2126, .7152, .0722])) > 180:
        color = "#" + "".join(f"{round(c*.55):02x}" for c in rgb)
    return (f'<g transform="translate({x} {y}) scale({size/24})">'
            f'<path fill="{color}" d="{esc(icon["path"])}"/></g>')


def tool_title(slug):
    return "Agentic AI" if slug == "agenticai" else ICONS[slug]["title"]


def path_icon(kind, x, y, color=ORANGE):
    paths = {
        "pin": "M12 22S3 13 3 8a9 9 0 0 1 18 0c0 5-9 14-9 14ZM12 5a3 3 0 1 0 0 6 3 3 0 0 0 0-6",
        "school": "M1 8 12 2l11 6-11 6ZM5 11v7q7 6 14 0v-7M23 8v11",
        "book": "M12 5Q6 1 1 4v16q5-3 11 1 6-4 11-1V4q-5-3-11 1v16",
    }
    return f'<path transform="translate({x} {y})" d="{paths[kind]}" fill="none" stroke="{color}" stroke-width="1.5" stroke-linejoin="round"/>'


def heat(count, maximum=24):
    if count <= 0:
        return HEAT[0]
    return HEAT[min(5, 1 + int(4 * math.log1p(count) / math.log1p(max(maximum, count))))]


def header(data, photo, sample_avatar):
    c = Card("01-header.svg", 590, f"{CONFIG['name']} — AI-focused engineer, speaker and mentor")
    c.css.append("""
    @keyframes tile{0%,3%,100%{opacity:0;transform:translate(var(--dx),var(--dy)) rotate(var(--r)) scale(.2)}
      18%,32%{opacity:1;transform:translate(0,0) rotate(0) scale(1)}
      42%,79%{opacity:0;transform:translate(0,0)}90%{opacity:1;transform:translate(0,0)}}
    @keyframes photo{0%,30%,92%,100%{opacity:0}43%,78%{opacity:1}88%{opacity:0}}
    @keyframes type{0%,4%{clip-path:inset(0 100% 0 0)}15%,82%{clip-path:inset(0 0 0 0)}96%,100%{clip-path:inset(0 100% 0 0)}}
    @keyframes role{0%,24%{opacity:1}25%,100%{opacity:0}}
    .tile{animation:tile 14s ease-in-out infinite;transform-box:fill-box;transform-origin:center}
    .photo{animation:photo 14s ease-in-out infinite}
    .role{opacity:0;animation:role 16s steps(1) infinite}
    .role:first-child{opacity:1}
    .typing{animation:type 4s steps(35) infinite}
    @media(prefers-reduced-motion:reduce){.tile{display:none}.role{display:none}.role:first-child{display:inline}}
    """)
    c.add(c.text(38, 38, "BOB.TS / THE HUMAN BEHIND THE COMMITS", 11, ORANGE, mono=True))
    c.defs += ['<clipPath id="avatar"><circle cx="248" cy="275" r="132"/></clipPath>',
               '<clipPath id="scan"><circle cx="248" cy="275" r="132"/></clipPath>']
    c.add('<circle cx="248" cy="275" r="188" fill="#141619" stroke="#26292E" stroke-dasharray="3 9"/>')
    weeks = [sum(day["count"] for day in week) for week in calendar_grid(data)[1]][-52:] if data else []
    for i, count in enumerate(weeks):
        a = i * 360 / 52
        length = 8 + 22*count/max(1, max(weeks))
        c.add(f'<rect x="245" y="{275-174-length:.2f}" width="6" height="{length:.2f}" rx="3" '
              f'fill="{heat(count, max(weeks))}" transform="rotate({a:.2f} 248 275)"/>')
    c.add('<g class="spin"><circle cx="248" cy="275" r="145" fill="none" stroke="url(#warm)" stroke-width="6" stroke-dasharray="680 231" stroke-linecap="round"/></g>')
    if photo:
        c.add(f'<image class="photo" href="{image_uri(photo)}" x="116" y="143" width="264" height="264" clip-path="url(#avatar)"/>')
    else:
        c.add(c.text(248, 304, "BF", 80, SAGE, 800, anchor="middle"))
    pixels = photo.resize((24, 24)) if photo else None
    rng = random.Random(17)
    tiles = []
    for row in range(24 if pixels else 0):
        for col in range(24):
            if (col-11.5)**2 + (row-11.5)**2 > 12**2:
                continue
            color = "#" + "".join(f"{v:02x}" for v in pixels.getpixel((col, row)))
            tiles.append(f'<rect class="tile" x="{116+col*11}" y="{143+row*11}" width="11.4" height="11.4" fill="{color}" '
                         f'style="--dx:{rng.randint(-260,260)}px;--dy:{rng.randint(-240,240)}px;--r:{rng.randint(-180,180)}deg;animation-delay:{rng.random()*.7:.2f}s"/>')
    if not STATIC:
        c.add('<g clip-path="url(#avatar)">' + "".join(tiles) + "</g>")
    c.add('<g clip-path="url(#scan)"><rect class="sweep" x="60" y="120" width="110" height="310" fill="url(#shine)" transform="skewX(-18)"/></g>')
    for i, slug in enumerate(CONFIG["tech_rings"][0]["tools"][:8]):
        angle = i*math.tau/8
        x, y = 248+211*math.cos(angle), 275+211*math.sin(angle)
        still = f'<circle cx="{x}" cy="{y}" r="20" fill="#202327" stroke="{BORDER}"/>' + logo(slug, x-10, y-10, 20)
        orbit = f'<g><animateTransform attributeName="transform" type="rotate" from="0 248 275" to="360 248 275" dur="40s" repeatCount="indefinite"/>{still}</g>'
        c.add(c.motion(orbit, still))
    c.add('<rect x="169" y="433" width="158" height="31" rx="15.5" fill="#202A20" stroke="#3B5835"/><circle cx="187" cy="449" r="4" fill="#8FD694" class="pulse"/>')
    c.add(c.text(201, 453, "OPEN TO IDEAS", 10, SAGE, mono=True))
    c.add(c.text(506, 117, "~/github $ whoami", 16, ORANGE, mono=True))
    c.add(c.text(500, 205, CONFIG["name"], 70, weight=800))
    roles = []
    for i, role in enumerate(CONFIG["roles"]):
        inner = c.text(507, 254, role, 18, BUTTER, mono=True)
        cursor_x = 507 + text_width(role, 18, True) + 10
        inner += f'<rect class="pulse" x="{cursor_x:.1f}" y="236" width="10" height="22" fill="{ORANGE}"/>'
        roles.append(f'<g class="role" style="animation-delay:-{16-i*4}s"><g class="typing">{inner}</g></g>')
    c.add(roles[0] if STATIC else "<g>" + "".join(roles) + "</g>")
    details = [(kind, value) for kind, value in [("pin", CONFIG["location"]), ("school", CONFIG["college"]),
                                                ("book", CONFIG["learning"])] if value]
    for i, (kind, value) in enumerate(details):
        y = 299+i*39
        c.add(path_icon(kind, 508, y-18))
        c.add(c.text(545, y, value, 17, MUTED))
    metrics = [(data["followers"], "FOLLOWERS"), (data["stars"], "STARS"),
               (data["repos"], "REPOS"), (data["total"], "THIS YEAR")] if data else []
    for i, (value, label) in enumerate(metrics):
        x = 507+i*177
        c.add(c.text(x, 457, f"{value:,}", 32, weight=800))
        c.add(c.text(x, 482, label, 10, MUTED, mono=True))
    c.add('<path d="M38 516H1242" stroke="#26292E"/>')
    c.add(c.text(38, 552, "THOUGHTFUL INTERFACES. TESTED CODE. SHARED KNOWLEDGE.", 12, MUTED, mono=True))
    if data:
        c.label("SAMPLE METRICS" if data["sample"] else f"AS OF {TODAY}")
    if sample_avatar:
        c.add(f'<rect x="181" y="374" width="134" height="23" rx="11" fill="{BG}" opacity=".85"/>')
        c.add(c.text(248, 389, "SAMPLE AVATAR", 10, BUTTER, mono=True, anchor="middle"))
    c.save()


def about(photo):
    c = Card("02-about.svg", 835, "About Bob — a conversation about craft")
    c.add('<circle cx="64" cy="55" r="22" fill="#2E4429"/>')
    if photo:
        c.defs.append('<clipPath id="mini-avatar"><circle cx="64" cy="55" r="22"/></clipPath>')
        c.add(f'<image href="{image_uri(photo.resize((64, 64)))}" x="42" y="33" width="44" height="44" clip-path="url(#mini-avatar)"/>')
    else:
        c.add(c.text(64, 62, "B", 24, SAGE, 800, anchor="middle"))
    c.add('<circle cx="81" cy="70" r="5" fill="#8FD694" stroke="#0F1012" stroke-width="3"/>')
    c.add(c.text(105, 50, "A little context", 23, weight=700))
    c.add(c.text(105, 75, "online · usually replies in a commit", 12, MUTED, mono=True))
    c.add(c.text(1240, 58, "02 / ABOUT", 11, ORANGE, mono=True, anchor="end"))
    c.add('<path d="M38 101H1242" stroke="#26292E"/>')
    c.css.append("""
    @keyframes bounce{50%{transform:translateY(-5px)}}
    .dot{animation:bounce .5s ease-in-out infinite}
    @media(prefers-reduced-motion:reduce){.dots{display:none}}
    """)
    for i, message in enumerate([item for pair in CONFIG["about"] for item in pair]):
        right = i % 2 == 1
        weight = 700 if right else 500
        width = text_width(message, 20, weight=weight) + 46
        if width > 1160:
            raise ValueError(f"Chat message is too wide: {message}")
        x, y = (1240-width if right else 40), 127+i*79
        fill, color = (ORANGE, BG) if right else ("#22252A", INK)
        dots = f'<rect x="{x}" y="{y}" width="86" height="51" rx="17" fill="#22252A"/>'
        for j in range(3):
            dots += f'<circle class="dot" style="animation-delay:{j*.12}s" cx="{x+25+j*17}" cy="{y+26}" r="4" fill="{MUTED}"/>'
        bubble = f'<rect x="{x:.2f}" y="{y}" width="{width:.2f}" height="55" rx="17" fill="{fill}"/>'
        bubble += c.text(round(x+22, 2), y+35, message, 20, color, weight)
        typing_start = (i*2.35+.1)/22*100
        reveal = (i*2.35+.85)/22*100
        c.css.append(
            f"@keyframes bubble{i}{{0%,{reveal:.3f}%{{opacity:0;transform:translateY(8px)}}"
            f"{reveal+1.5:.3f}%,92%{{opacity:1;transform:translateY(0)}}98%,100%{{opacity:0}}}}"
            f".bubble{i}{{animation:bubble{i} 22s ease-in-out infinite}}"
            f"@keyframes dots{i}{{0%,{typing_start:.3f}%{{opacity:0}}"
            f"{typing_start+.1:.3f}%,{reveal-.1:.3f}%{{opacity:1}}{reveal:.3f}%,100%{{opacity:0}}}}"
            f".dots{i}{{animation:dots{i} 22s linear infinite}}")
        if not STATIC:
            c.add(f'<g class="dots dots{i}">{dots}</g>')
        c.add(f'<g class="bubble{i}">{bubble}</g>')
    c.add(c.text(40, 801, "LESS NOISE. MORE INTENT.", 11, MUTED, mono=True))
    c.add(c.text(1240, 801, "A CONVERSATION, NOT A SKILL SCORE.", 11, MUTED, mono=True, anchor="end"))
    c.save()


def tech_stack():
    tool_count = sum(len(ring["tools"]) for ring in CONFIG["tech_rings"])
    c = Card("03-tech-stack.svg", 680, f"Tech stack — {tool_count} tools on three kinetic rings")
    c.heading("03", "A toolkit, not a comfort zone.", "TECH STACK")
    c.label("CORE SKILLS + ECOSYSTEM")
    for index, ring in enumerate(CONFIG["tech_rings"]):
        cx, cy = 226+index*414, 338
        accent = [ORANGE, SAGE, BUTTER][index]
        c.add(c.text(cx, 151, ring["title"].split(" / ")[0], 14, accent, mono=True, anchor="middle"))
        c.add(c.text(cx, 175, ring["title"].split(" / ")[1], 11, MUTED, mono=True, anchor="middle"))
        c.add(f'<ellipse cx="{cx}" cy="{cy+127}" rx="167" ry="25" fill="#070809" opacity=".8"/>')
        c.add(f'<ellipse cx="{cx}" cy="{cy}" rx="167" ry="83" transform="rotate(-16 {cx} {cy})" fill="none" stroke="{BORDER}" stroke-width="2"/>')
        c.defs.append(f'<clipPath id="back{index}"><rect x="{cx-215}" y="190" width="430" height="{cy-190}"/></clipPath>')
        c.defs.append(f'<clipPath id="front{index}"><rect x="{cx-215}" y="{cy}" width="430" height="240"/></clipPath>')
        animated_parts, still_back, still_front = [], [], []
        for i, slug in enumerate(ring["tools"]):
            ball = ('<circle r="30" fill="url(#ball)" filter="url(#shadow)"/>'
                    '<circle r="30" fill="url(#rim)"/><ellipse cx="-9" cy="-15" rx="11" ry="5" fill="white" opacity=".7"/>'
                    + logo(slug, -14, -14, 28))
            points, scales, opacities = [], [], []
            direction = 1 if index != 1 else -1
            for step in range(49):
                a = i*math.tau/len(ring["tools"]) + direction*step*math.tau/48
                px = 165*math.cos(a)
                py = 77*math.sin(a)-.22*px
                points.append(f"{px:.2f} {py:.2f}")
                scales.append(f"{.76+.22*math.sin(a):.3f}")
                opacities.append(f"{.69+.3*math.sin(a):.3f}")
            a = i*math.tau/len(ring["tools"])
            px, py = 165*math.cos(a), 77*math.sin(a)-.22*165*math.cos(a)
            scale = .76+.22*math.sin(a)
            still = f'<g transform="translate({cx+px:.2f} {cy+py:.2f}) scale({scale:.3f})">{ball}</g>'
            (still_front if py >= 0 else still_back).append(still)
            animated_parts.append(
                f'<g><animateTransform attributeName="transform" type="translate" values="{";".join(points)}" dur="24s" repeatCount="indefinite"/>'
                f'<g><animateTransform attributeName="transform" type="scale" values="{";".join(scales)}" dur="24s" repeatCount="indefinite"/>'
                f'<animate attributeName="opacity" values="{";".join(opacities)}" dur="24s" repeatCount="indefinite"/>{ball}</g></g>')
        all_items = f'<g transform="translate({cx} {cy})">{"".join(animated_parts)}</g>'
        c.add(c.motion(f'<g clip-path="url(#back{index})">{all_items}</g>', "".join(still_back)))
        c.add(f'<ellipse cx="{cx}" cy="{cy+6}" rx="141" ry="49" fill="{BG}" stroke="{BORDER}"/>')
        c.add(c.text(cx, cy+4, ["BUILD", "VERIFY", "SHIP"][index], 24, accent, 800, anchor="middle"))
        c.add(c.text(cx, cy+27, f'{len(ring["tools"])} TOOLS / ONE ORBIT', 9, MUTED, mono=True, anchor="middle"))
        c.add(c.motion(f'<g clip-path="url(#front{index})">{all_items}</g>', "".join(still_front)))
        for row, line in enumerate(wrap(" · ".join(tool_title(slug) for slug in ring["tools"]), 348, 13)):
            c.add(c.text(cx, 519+row*24, line, 13, MUTED, anchor="middle"))
    c.add(c.text(38, 644, "AI FOCUSED / TESTING MINDED / ALWAYS EXPLORING", 11, MUTED, mono=True))
    c.save()


def rank_for(value, thresholds=(100, 500, 1500, 4000, 10000)):
    level = sum(value >= t for t in thresholds)
    return ["B", "B+", "A-", "A", "A+", "S"][level]


def stats(data):
    c = Card("04-stats.svg", 480, "GitHub statistics — logarithmic isometric bars", 630)
    c.heading("04", "Built in public.", "GITHUB STATS")
    c.label("SAMPLE" if data["sample"] else f"AS OF {TODAY}")
    metrics = [(data["commits"], "COMMITS / YR"), (data["prs"], "PRS"),
               (data["issues"], "ISSUES"), (data["contributed"], "CONTRIB. REPOS")]
    maximum = max(v for v, _ in metrics)
    c.add('<path d="m35 361 322 0 44-23-322 0Z" fill="#181B1E" stroke="#33373D"/>')
    for i, (value, label) in enumerate(metrics):
        x, floor = 53+i*80, 352
        height = 177*math.log1p(value)/math.log1p(max(1, maximum))
        color = [ORANGE, BUTTER, SAGE, BLUSH][i]
        shapes = (f'<path d="M{x} {floor}v{-height:.2f}l16-10v{height:.2f}Z" fill="{color}" opacity=".6"/>'
                  f'<path d="M{x+16} {floor-10}v{-height:.2f}h35v{height:.2f}Z" fill="{color}" opacity=".9"/>'
                  f'<path d="m{x} {floor-height:.2f} 16-10h35l-16 10Z" fill="{color}"/>')
        c.add(f'<g class="grow" style="animation-delay:{i*.18}s">{shapes}</g>')
        c.add(c.text(x+25, round(floor-height-23, 2), f"{value:,}", 16, color, 700, anchor="middle",
                     extra='class="float"'))
        c.add(c.text(x+23, 385, label, 8, MUTED, mono=True, anchor="middle"))
    score = data["commits"] + data["prs"]*3 + data["stars"]*4 + data["followers"]*2
    coin = ('<ellipse cx="498" cy="288" rx="67" ry="72" fill="#80511B"/>'
            '<circle cx="493" cy="280" r="68" fill="url(#gold)" stroke="#FFE4A0" stroke-width="2"/>'
            '<circle cx="493" cy="280" r="55" fill="none" stroke="#8A5E23" stroke-width="2" stroke-dasharray="2 5"/>'
            + c.text(493, 296, rank_for(score), 44, "#593E16", 800, anchor="middle"))
    c.add(f'<g class="flip">{coin}</g>')
    c.add(c.text(493, 385, "LOCAL RANK", 10, BUTTER, mono=True, anchor="middle"))
    c.add(c.text(38, 437, "COMMITS: LAST YEAR · OTHER COUNTS: ALL TIME", 9, MUTED, mono=True))
    c.add(c.text(38, 456, "RANK IS A PLAYFUL LOCAL SCORE, NOT A GITHUB RATING.", 8, MUTED, mono=True))
    c.save()


def arc_point(cx, cy, rx, ry, angle):
    return cx+rx*math.cos(angle), cy+ry*math.sin(angle)


def donut_sector(cx, cy, start, end, outer=(154, 91), inner=(85, 50)):
    p1, p2 = arc_point(cx, cy, *outer, start), arc_point(cx, cy, *outer, end)
    p3, p4 = arc_point(cx, cy, *inner, end), arc_point(cx, cy, *inner, start)
    large = int(end-start > math.pi)
    return (f"M{p1[0]:.2f} {p1[1]:.2f}A{outer[0]} {outer[1]} 0 {large} 1 {p2[0]:.2f} {p2[1]:.2f}"
            f"L{p3[0]:.2f} {p3[1]:.2f}A{inner[0]} {inner[1]} 0 {large} 0 {p4[0]:.2f} {p4[1]:.2f}Z")


def languages(data):
    c = Card("05-languages.svg", 480, "Most used languages — source bytes, not proficiency", 630)
    c.heading("04", "The language mix.", "BY SOURCE BYTES")
    c.label("SAMPLE" if data["sample"] else f"AS OF {TODAY}")
    values = sorted(data["languages"].items(), key=lambda item: (-item[1], item[0]))
    if len(values) > 5:
        values = values[:5] + [("Other", sum(v for _, v in values[5:]))]
    total = sum(v for _, v in values)
    if not total:
        c.add(c.text(315, 240, "No public source bytes available.", 18, MUTED, anchor="middle"))
        c.save()
        return
    colors = [ORANGE, BUTTER, SAGE, BLUSH, "#B7AD9E", "#63715C"]
    start = -math.pi/2
    c.css.append("""
    @keyframes drop{0%,5%{transform:translateY(-70px);opacity:0}25%,100%{transform:translateY(0);opacity:1}}
    @keyframes lift{0%,25%,100%{transform:translateY(0)}45%,70%{transform:translateY(-12px)}}
    .slice{animation:drop 8s ease-out infinite}.top-language{animation:lift 8s ease-in-out infinite}
    """)
    for i, (_, value) in enumerate(values):
        end = start+math.tau*value/total
        path = donut_sector(226, 237, start, end)
        # Extrude only the near half of the outer ellipse.
        front_start, front_end = max(0, start), min(math.pi, end)
        wall = ""
        if front_start < front_end:
            p1, p2 = arc_point(226, 237, 154, 91, front_start), arc_point(226, 237, 154, 91, front_end)
            wall = (f'<path d="M{p1[0]} {p1[1]}A154 91 0 0 1 {p2[0]} {p2[1]}v23'
                    f'A154 91 0 0 0 {p1[0]} {p1[1]+23}Z" fill="{colors[i]}" opacity=".5"/>')
        shape = wall + f'<path d="{path}" fill="{colors[i]}" stroke="{BG}" stroke-width="2"/>'
        if i == 0:
            shape = f'<g class="top-language">{shape}</g>'
        c.add(f'<g class="slice" style="animation-delay:{i*.12}s">{shape}</g>')
        start = end
    c.add(c.text(226, 235, "</>", 28, weight=800, anchor="middle"))
    c.add(c.text(226, 258, "SOURCE MIX", 9, MUTED, mono=True, anchor="middle"))
    for i, (name, value) in enumerate(values):
        y = 169+i*37
        c.add(f'<rect x="410" y="{y-11}" width="9" height="9" rx="3" fill="{colors[i]}"/>')
        c.add(c.text(430, y, name, 13, INK))
        c.add(c.text(587, y+16, f"{value/total:.1%}", 11, MUTED, mono=True, anchor="end"))
    c.add(c.text(38, 426, "PUBLIC, OWNED, NON-FORK REPOSITORIES", 10, MUTED, mono=True))
    c.add(c.text(38, 451, "BYTE SHARE IS NOT A MEASURE OF PROFICIENCY.", 9, MUTED, mono=True))
    c.save()


def streak_values(days):
    counts = {dt.date.fromisoformat(d["date"]): d["contributionCount"] for d in days}
    end = TODAY if counts.get(TODAY, 0) else TODAY-dt.timedelta(days=1)
    current, cursor = 0, end
    while counts.get(cursor, 0) > 0:
        current += 1
        cursor -= dt.timedelta(days=1)
    longest, run, run_start, best = 0, 0, None, None
    previous = None
    for date, value in sorted(counts.items()):
        if value > 0:
            if previous is None or date-previous != dt.timedelta(days=1):
                run = 0
            if not run:
                run_start = date
            run += 1
            if run > longest:
                longest, best = run, (run_start, date)
        else:
            run = 0
        previous = date
    return current, (end-dt.timedelta(days=current-1), end) if current else None, longest, best


def date_range(pair):
    return "No active days" if not pair else f"{pair[0]:%b %d, %Y} - {pair[1]:%b %d, %Y}"


def streak(data):
    c = Card("06-streak.svg", 310, "Contribution streaks — within the loaded one-year calendar")
    c.heading("05", "Small steps. Long game.", "CONSISTENCY")
    c.label("SAMPLE / ONE-YEAR WINDOW" if data["sample"] else "ONE-YEAR WINDOW")
    current, current_range, longest, longest_range = streak_values(data["days"])
    for x in [430, 850]:
        c.add(f'<path d="M{x} 126v134" stroke="{BORDER}"/>')
    for x, value, title, dates in [
        (220, data["total"], "TOTAL CONTRIBUTIONS", (dt.date.fromisoformat(data["days"][0]["date"]), TODAY)),
        (640, current, "CURRENT STREAK / DAYS", current_range),
        (1060, longest, "LONGEST IN WINDOW / DAYS", longest_range),
    ]:
        c.add(c.text(x, 192, f"{value:,}", 48, ORANGE if x == 640 else INK, 800, anchor="middle"))
        c.add(c.text(x, 226, title, 11, MUTED, mono=True, anchor="middle"))
        c.add(c.text(x, 258, date_range(dates), 10, MUTED, mono=True, anchor="middle"))
    c.add('<circle cx="640" cy="173" r="56" fill="none" stroke="#26292E" stroke-width="3"/>')
    circumference = math.tau*56
    c.css.append("@keyframes ring-draw{0%,10%{stroke-dashoffset:var(--circ)}40%,100%{stroke-dashoffset:0}}.ring-progress{animation:ring-draw 8s ease-out infinite}")
    c.add(f'<circle class="ring-progress" style="--circ:{circumference:.2f}" cx="640" cy="173" r="56" fill="none" stroke="{ORANGE}" stroke-width="3" stroke-linecap="round" stroke-dasharray="{circumference*min(current/30,1):.2f} {circumference:.2f}" transform="rotate(-90 640 173)"/>')
    flame = f'<path d="M640 100c-14-12-17-24-9-33 0 9 7 11 9 2 17 17 20 24 11 31 1-9-5-12-6-15-1 6-8 9-5 15Z" fill="{ORANGE}" class="float"/>'
    c.add(flame)
    c.save()


def calendar_grid(data):
    end = TODAY
    start = end-dt.timedelta(days=(end.weekday()+1) % 7+52*7)
    counts = {d["date"]: d["contributionCount"] for d in data["days"]}
    return start, [[{"date": start+dt.timedelta(days=col*7+row),
                     "count": counts.get((start+dt.timedelta(days=col*7+row)).isoformat(), 0),
                     "available": (start+dt.timedelta(days=col*7+row)).isoformat() in counts}
                    for row in range(7)] for col in range(53)]


def tetris(data):
    c = Card("07-contribution-tetris.svg", 430, "Contribution Tetris — real contribution dates, 53 columns by 7 days")
    c.heading("06", "Contribution Tetris.", "ONE DAY AT A TIME")
    c.label("SAMPLE CALENDAR" if data["sample"] else f"THROUGH {TODAY}")
    c.css.append("""
    @keyframes today{50%{stroke-width:3;stroke:#FF8A3D}}
    .cell{transform-box:fill-box;transform-origin:center}
    .today{animation:today 2s ease-in-out infinite}
    """)
    start, grid = calendar_grid(data)
    cell, step, left, top = 15, 21, 94, 194
    c.add('<path d="M74 105H1220" stroke="#535044" stroke-width="4"/><path d="M74 110H1220" stroke="#26292E"/>')
    c.defs.append(f'<clipPath id="drop-zone"><rect x="{left-5}" y="{top-5}" width="1122" height="157"/></clipPath>')
    c.defs.append('<mask id="squares"><rect width="1280" height="430" fill="black"/>'
                  + "".join(f'<rect x="{left+col*step}" y="{top+row*step}" width="{cell}" height="{cell}" rx="3" fill="white"/>'
                            for col in range(53) for row in range(7))+"</mask>")
    peak = max((d for d in data["days"]), key=lambda d: d["contributionCount"])
    last_month = None
    max_count = max(d["contributionCount"] for d in data["days"])
    for col, days in enumerate(grid):
        month = days[0]["date"].month
        if month != last_month and col < 51:
            c.add(c.text(left+col*step, 181, days[0]["date"].strftime("%b"), 10, MUTED, mono=True))
            last_month = month
        cells = ""
        for row, day in enumerate(days):
            if day["date"] > TODAY:
                fill = BG
            else:
                fill = heat(day["count"], max_count)
            x, y = left+col*step, top+row*step
            tooltip = f'{day["date"]}: {day["count"]} contributions'
            if day["date"].isoformat() == peak["date"]:
                tooltip += " — busiest day"
            if not day["available"] and day["date"] <= TODAY:
                tooltip = f'{day["date"]}: outside loaded calendar'
            cells += f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="3" fill="{fill}"><title>{esc(tooltip)}</title></rect>'
            if day["date"] == TODAY:
                cells += f'<rect class="today" x="{x}" y="{y}" width="{cell}" height="{cell}" rx="3" fill="none" stroke="{BUTTER}"/>'
        release = (.6+col*.14)/16*100
        c.css.append(
            f"@keyframes cell{col}{{0%,{release:.3f}%{{opacity:0;transform:translateY(-70px)}}"
            f"{release+.2:.3f}%{{opacity:1;transform:translateY(-70px)}}"
            f"{release+2:.3f}%{{opacity:1;transform:translateY(4px)}}"
            f"{release+2.7:.3f}%{{transform:translateY(-2px)}}"
            f"{release+3.3:.3f}%,78%{{opacity:1;transform:translateY(0) scale(1)}}"
            "86%{opacity:0;transform:translateY(0) scale(1.6)}100%{opacity:0;transform:translateY(0)}}"
            f".col{col}{{animation:cell{col} 16s linear infinite}}")
        c.add(f'<g clip-path="url(#drop-zone)"><g class="cell col{col}">{cells}</g></g>')
    for row, label in [(1, "Mon"), (3, "Wed"), (5, "Fri")]:
        c.add(c.text(43, top+row*step+12, label, 10, MUTED, mono=True))
    c.add('<g mask="url(#squares)"><rect class="sweep" x="40" y="190" width="130" height="160" fill="url(#shine)"/></g>')
    crane = (f'<rect x="-18" y="-8" width="36" height="16" rx="3" fill="{BUTTER}"/>'
             '<circle cx="-11" cy="9" r="4" fill="#70633D"/><circle cx="11" cy="9" r="4" fill="#70633D"/>')
    claw = (f'<path d="M0 10v34m-12-1v9l8 6m16-15v9l-8 6" fill="none" stroke="{BUTTER}" stroke-width="2"/>'
            f'<rect x="-7" y="48" width="14" height="14" rx="2" fill="{ORANGE}"/>')
    still = f'<g transform="translate({left+52*step+7} 105)">{crane}{claw}</g>'
    keytimes = "0;" + ";".join(f"{(.6+i*.14)/16:.5f}" for i in range(53)) + ";.78;.87;1"
    positions = [f"{left+7} 105"] + [f"{left+i*step+7} 105" for i in range(53)]
    positions += [positions[-1], f"{left+7} 105", f"{left+7} 105"]
    c.add(c.motion(
        f'<g><animateTransform attributeName="transform" type="translate" values="{";".join(positions)}" keyTimes="{keytimes}" calcMode="discrete" dur="16s" repeatCount="indefinite"/>'
        f'{crane}<g>{claw}<animateTransform attributeName="transform" type="translate" values="0 0;0 12;0 0" dur=".14s" repeatCount="indefinite"/></g></g>', still))
    c.add(c.text(40, 381, f'{data["total"]:,} CONTRIBUTIONS / LAST YEAR', 12, INK, mono=True))
    c.add(c.text(40, 407, f'PEAK: {peak["contributionCount"]} ON {peak["date"]} · UNLOADED EDGE DAYS ARE EMPTY', 9, MUTED, mono=True))
    c.add(c.text(990, 387, "Less", 11, MUTED, mono=True))
    for i, color in enumerate(HEAT):
        c.add(f'<rect x="{1031+i*23}" y="375" width="16" height="16" rx="3" fill="{color}"/>')
    c.add(c.text(1210, 387, "More", 11, MUTED, mono=True, anchor="end"))
    c.save()


def activity(data):
    c = Card("08-activity.svg", 420, "Contribution activity — last 60 days as an extruded ribbon")
    c.heading("07", "The rhythm of showing up.", "60-DAY ACTIVITY")
    c.label("SAMPLE" if data["sample"] else f"AS OF {TODAY}")
    counts = {day["date"]: day["contributionCount"] for day in data["days"]}
    dates = [TODAY-dt.timedelta(days=59-i) for i in range(60)]
    values = [counts.get(date.isoformat(), 0) for date in dates]
    max_value = max(1, max(values))
    for i in range(11):
        x = 66+i*109
        c.add(f'<path d="m{x} 331 43-31" stroke="#26292E"/>')
    for i in range(5):
        y = 331-i*8
        c.add(f'<path d="M{66+i*11} {y}h1090" stroke="#22252A"/>')
    points = [(76+i*18.5, 322-value/max_value*145) for i, value in enumerate(values)]
    front = f"M{points[0][0]} 331 " + " ".join(f"L{x:.2f} {y:.2f}" for x, y in points) + f"L{points[-1][0]} 331Z"
    c.defs.append(f'<linearGradient id="ribbon-face" x2="0" y2="1"><stop stop-color="{ORANGE}"/><stop offset="1" stop-color="#5B3723"/></linearGradient>')
    shapes = f'<path d="{front}" fill="url(#ribbon-face)" stroke="#FF8A3D" stroke-width=".5"/>'
    for i in range(59):
        x1, y1 = points[i]
        x2, y2 = points[i+1]
        color = ORANGE if max(values[i:i+2])/max_value > .65 else BUTTER
        shapes += f'<path d="M{x1:.2f} {y1:.2f}l28-20L{x2+28:.2f} {y2-20:.2f}l-28 20Z" fill="{color}" stroke="#0F1012" stroke-width=".6"/>'
    c.add(f'<g class="grow">{shapes}</g>')
    ridge = "M" + " L".join(f"{x+14:.2f} {y-10:.2f}" for x, y in points)
    moving = f'<circle r="5" fill="{INK}" stroke="{ORANGE}" stroke-width="2"><animateMotion path="{ridge}" dur="8s" repeatCount="indefinite"/></circle>'
    peak = max(range(60), key=lambda i: values[i])
    px, py = points[peak]
    c.add(c.motion(moving, f'<circle cx="{px+14}" cy="{py-10}" r="5" fill="{INK}"/>'))
    tag_x = min(1110, max(93, px))
    c.add(f'<path d="M{px+14} {py-22}V128H{tag_x}" fill="none" stroke="{ORANGE}" stroke-dasharray="3 4"/>')
    c.add(c.text(round(tag_x, 2), 119, f"PEAK / {values[peak]}", 11, BUTTER, mono=True, anchor="middle"))
    c.add(c.text(66, 371, dates[0].strftime("%b %d"), 11, MUTED, mono=True))
    c.add(c.text(1208, 371, TODAY.strftime("%b %d"), 11, MUTED, mono=True, anchor="end"))
    c.add(c.text(640, 396, "EVERY RIDGE IS A DAY. THE QUIET DAYS COUNT, TOO.", 10, MUTED, mono=True, anchor="middle"))
    c.save()


def trophies(data):
    c = Card("09-trophies.svg", 475, "Trophy cabinet — locally ranked public GitHub metrics")
    c.heading("08", "Milestones, in good company.", "TROPHY CABINET")
    c.label("LOCAL THRESHOLDS / SAMPLE" if data["sample"] else "LOCAL THRESHOLDS")
    created = dt.date.fromisoformat(data["created"])
    years = TODAY.year-created.year-((TODAY.month, TODAY.day) < (created.month, created.day))
    metrics = [("COMMITS / YR", data["commits"], [100, 500, 2000]),
               ("STARS", data["stars"], [10, 100, 1000]), ("PULL REQUESTS", data["prs"], [10, 100, 500]),
               ("REPOS", data["repos"], [10, 50, 150]), ("FOLLOWERS", data["followers"], [10, 100, 1000]),
               ("ISSUES", data["issues"], [10, 100, 500]), ("YEARS", years, [1, 5, 10])]
    for i, (label, value, thresholds) in enumerate(metrics):
        x = 111+i*176
        level = sum(value >= threshold for threshold in thresholds)
        colors = ["#9D775E", "#CD8E5B", "#C7CDD4", BUTTER]
        color = colors[level]
        c.defs.append(f'<linearGradient id="metal{i}"><stop stop-color="{color}"/><stop offset=".33" stop-color="#F3EEE6"/><stop offset=".56" stop-color="{color}"/><stop offset="1" stop-color="#655E50"/><animateTransform attributeName="gradientTransform" type="translate" values="-.2 0;.2 0;-.2 0" dur="7s" repeatCount="indefinite"/></linearGradient>' if not STATIC else f'<linearGradient id="metal{i}"><stop stop-color="{color}"/><stop offset=".35" stop-color="#F3EEE6"/><stop offset=".7" stop-color="{color}"/><stop offset="1" stop-color="#655E50"/></linearGradient>')
        # Reduced motion uses a separate, non-SMIL metallic gradient.
        c.defs.append(f'<linearGradient id="metal-static{i}"><stop stop-color="{color}"/><stop offset=".35" stop-color="#F3EEE6"/><stop offset="1" stop-color="{color}"/></linearGradient>')
        c.add(f'<path d="m{x-64} 122 128 0 10 185h-148Z" fill="{color}" opacity=".035"/>')
        pedestal = (f'<path d="m{x-58} 316 21-14h95l-21 14Z" fill="#353A3E"/>'
                    f'<path d="M{x-58} 316h95v29h-95Z" fill="#202327"/>'
                    f'<path d="m{x+37} 316 21-14v29l-21 14Z" fill="#15171A"/>')
        c.add(pedestal)
        cup = (f'<path d="M{x-33} 189q-27-12-27 12t38 30m55-42q27-12 27 12t-38 30" fill="none" stroke="PAINT" stroke-width="8"/>'
               f'<path d="M{x-37} 176h74v34q0 36-32 41v27h23v10h-56v-10h23v-27q-32-5-32-41Z" fill="PAINT" stroke="#0F1012" stroke-width="1"/>'
               f'<ellipse cx="{x}" cy="176" rx="37" ry="8" fill="PAINT"/>'
               + c.text(x, 218, ["B", "A", "AA", "S"][level], 22, "#59442B", 800, anchor="middle"))
        animated = cup.replace("PAINT", f"url(#metal{i})")
        still = cup.replace("PAINT", f"url(#metal-static{i})")
        c.add(f'<g class="float" style="animation-delay:{i*.4}s">{c.motion(animated, still)}</g>')
        c.add(c.text(x, 370, f"{value:,}", 23, INK, 800, anchor="middle"))
        c.add(c.text(x, 395, label, 9, MUTED, mono=True, anchor="middle"))
        target = next((threshold for threshold in thresholds if threshold > value), thresholds[-1])
        c.add(f'<rect x="{x-51}" y="411" width="102" height="4" rx="2" fill="{BORDER}"/>'
              f'<rect x="{x-51}" y="411" width="{102*min(value/target,1):.2f}" height="4" rx="2" fill="{color}"/>')
        c.add(c.text(x, 436, f"{min(value,target):,} / {target:,}", 9, MUTED, mono=True, anchor="middle"))
    c.save()


def achievement_cards(badges, sample):
    c = Card("10-achievements.svg", 345, "GitHub achievements — original hexagonal badge interpretations")
    c.heading("09", "A few side quests.", "GITHUB ACHIEVEMENTS")
    c.label("SAMPLE BADGES / NOT VERIFIED" if sample else "SCRAPED FROM PUBLIC PROFILE")
    displayed = badges[:7]
    c.css.append("@keyframes badge-in{0%{opacity:0;transform:rotate(-60deg) scale(.3)}14%,100%{opacity:1;transform:rotate(0) scale(1)}}.badge-in{animation:badge-in 13s ease-out infinite;transform-box:fill-box;transform-origin:center}")
    for i, badge in enumerate(displayed):
        x, y = 640+(i-(len(displayed)-1)/2)*174, 193
        color = [ORANGE, BUTTER, SAGE, BLUSH][i % 4]
        vertices = " ".join(f"{x+53*math.cos(math.pi/6+j*math.tau/6):.2f},{y+53*math.sin(math.pi/6+j*math.tau/6):.2f}" for j in range(6))
        glyphs = [
            "M-22 8Q0-24 22 8L10 6 0 22-10 6ZM-3-10l13-14-2 21",
            "M0-26 7-7 27-7 11 6 17 26 0 13-17 26-11 6-27-7-7-7Z",
            "M-17 20 5-25 1-3h17L-8 25-2 5Z",
            "M-18 17v-34h13l5 8 5-8h13v34M-18 0h36",
            "M-22 0h44M0-22v44M-16-16l32 32m-32 0 32-32",
            "M0-25 24-10-9 25l5-25Z",
            "M-24 12-10-20 1 10 14-20 23 12Z",
        ]
        shape = (f'<polygon points="{vertices}" fill="#202327" stroke="{color}" stroke-width="2"/>'
                 f'<path transform="translate({x} {y})" d="{glyphs[i]}" fill="none" stroke="{color}" stroke-width="3" stroke-linejoin="round"/>')
        c.add(f'<g class="badge-in" style="animation-delay:{i*.13}s"><g class="flip" style="animation-delay:{i*.8}s">{shape}</g></g>')
        if badge["tier"] > 1:
            c.add(f'<rect x="{x+23}" y="{y+25}" width="36" height="25" rx="12" fill="{color}"/>')
            c.add(c.text(x+41, y+42, f'x{badge["tier"]}', 12, BG, mono=True, anchor="middle"))
        for j, line in enumerate(wrap(badge["name"], 154, 15)):
            c.add(c.text(x, 279+j*20, line, 15, INK, 700, anchor="middle"))
    c.add(c.text(38, 324, "ORIGINAL GLYPHS / GITHUB BADGE NAMES / TIERS AS PUBLISHED", 9, MUTED, mono=True))
    c.save()


def platform_cards():
    for i, platform in enumerate(CONFIG["platforms"]):
        c = Card(f"11-platform-{i+1}.svg", 272, f'{platform["name"]} — competitive programming', 630, ACCENTS[i])
        c.add('<g opacity=".09">' + logo(platform["icon"], 413, 35, 185, BG) + "</g>")
        c.add(c.text(32, 34, "10 / COMPETITIVE PROGRAMMING", 10, BG, mono=True))
        c.add(logo(platform["icon"], 32, 61, 31, BG))
        c.add(c.text(77, 86, platform["name"], 30, BG, 800))
        c.add(c.lines(32, 146, platform["tagline"], 420, 26, BG, 34, 700))
        c.add(c.text(32, 247, "EXPLORE THE PLATFORM  /  OPEN LINK", 10, BG, mono=True))
        c.add('<rect class="sweep" x="0" y="0" width="140" height="272" fill="url(#shine)"/>')
        c.save()


def projects():
    for i, project in enumerate(CONFIG["projects"]):
        c = Card(f"12-project-{i+1}.svg", 290, f'{project["name"]} — {project["description"]}', 630, ACCENTS[i])
        c.add(c.text(32, 35, f"11 / SELECTED WORK / 0{i+1}", 10, BG, mono=True))
        c.add(logo("github", 550, 108, 108, BG).replace("<g ", '<g opacity=".08" ', 1))
        c.add(c.text(32, 91, project["name"], 32, BG, 800))
        c.add('<rect x="514" y="21" width="84" height="26" rx="13" fill="none" stroke="#0F1012" opacity=".45"/>')
        c.add(c.text(556, 39, "Public", 12, BG, mono=True, anchor="middle"))
        lines = wrap(project["description"], 552, 21)
        if len(lines) > 2:
            raise ValueError(f'Project description exceeds two lines: {project["name"]}')
        c.add(c.lines(32, 136, project["description"], 552, 21, BG, 30))
        width = text_width(project["language"], 12, True)+34
        c.add(f'<rect x="32" y="224" width="{width}" height="31" rx="15" fill="#0F1012" opacity=".1"/>')
        c.add(c.text(49, 245, project["language"], 12, BG, mono=True))
        for j, slug in enumerate(project["tech"]):
            x = 520+j*43
            c.add(f'<rect x="{x}" y="223" width="34" height="34" rx="10" fill="#0F1012" opacity=".1"/>')
            c.add(logo(slug, x+8, 231, 18, BG))
        c.save()


def links_footer():
    for i, link in enumerate(CONFIG["links"]):
        c = Card(f"13-link-{i+1}.svg", 90, f'Visit {link["label"]}', 170)
        c.add(logo(link["icon"], 74, 15, 22, INK))
        c.add(c.text(85, 59, link["label"], 13, INK, 700, anchor="middle"))
        c.add(f'<path class="pulse" d="M51 74h68" stroke="{ACCENTS[i%4]}" stroke-width="3" stroke-linecap="round" filter="url(#glow)"/>')
        c.save()
    c = Card("14-footer.svg", 175, "Thanks for stopping by — let's build something that scales.")
    message = "Thanks for stopping by — let's build something that scales."
    c.css.append("@keyframes footer-type{0%,5%{clip-path:inset(0 100% 0 0)}55%,92%{clip-path:inset(0 0 0 0)}100%{clip-path:inset(0 100% 0 0)}}.footer-type{animation:footer-type 12s steps(65) infinite}")
    width = text_width(message, 19, True)
    x = (1280-width)/2
    c.add('<g class="footer-type">' + c.text(round(x, 2), 79, message, 19, INK, mono=True)
          + f'<rect class="pulse" x="{x+width+9:.2f}" y="60" width="11" height="23" fill="{ORANGE}"/></g>')
    c.add(c.text(640, 128, "BUILT WITH PYTHON + SVG / NO JAVASCRIPT / MADE TO KEEP MOVING", 10, MUTED, mono=True, anchor="middle"))
    c.save()


def readme(has_data, has_achievements):
    def image(file, alt, width="100%", href=None):
        tag = f'<img src="profile/cards/{file}" alt="{esc(alt)}" width="{width}" />'
        return f'<a href="{esc(href)}">{tag}</a>' if href else tag

    def row(items):
        return '<p align="center">\n  ' + "\n  ".join(items) + "\n</p>\n"

    content = f"""<!-- Generated by profile/render.py. Edit profile/config.json, not this file. -->
# {CONFIG['name']} · bob.ts

{CONFIG['roles'][0]} · {CONFIG['roles'][1]} · {CONFIG['location']}

"""
    content += row([image("01-header.svg", f"{CONFIG['name']}: AI-focused engineer, speaker and mentor")])
    content += row([f'<img src="https://komarev.com/ghpvc/?username={esc(CONFIG["username"])}&amp;color=FF8A3D&amp;style=flat-square&amp;label=PROFILE+VIEWS" alt="Profile views" />'])
    content += row([image("02-about.svg", "About me: thoughtful interfaces, tested code and shared knowledge")])
    tool_count = sum(len(ring["tools"]) for ring in CONFIG["tech_rings"])
    content += row([image("03-tech-stack.svg", f"{tool_count} tools, including Agentic AI, Copilot and Claude")])
    if has_data:
        content += row([image("04-stats.svg", "GitHub stats and playful local rank", "49%"),
                        image("05-languages.svg", "Most used languages by public source bytes", "49%")])
    metric_cards = [
        ("06-streak.svg", "Contribution streaks within the last year"),
        ("07-contribution-tetris.svg", "53 by 7 contribution calendar, animated as Tetris"),
        ("08-activity.svg", "Last 60 days of contribution activity"),
        ("09-trophies.svg", "Seven locally ranked GitHub milestone trophies"),
    ]
    for file, alt in metric_cards if has_data else []:
        content += row([image(file, alt)])
    if has_achievements:
        content += row([image("10-achievements.svg", "GitHub achievements with tiers")])
    for start in (0, 2):
        content += row([image(f"11-platform-{i+1}.svg", CONFIG["platforms"][i]["name"] + ": practice resources",
                              "49%", CONFIG["platforms"][i]["url"]) for i in range(start, start+2)])
    for start in (0, 2):
        content += row([image(f"12-project-{i+1}.svg", CONFIG["projects"][i]["name"] + ": " + CONFIG["projects"][i]["description"],
                              "49%", CONFIG["projects"][i]["url"]) for i in range(start, start+2)])
    content += row([image(f"13-link-{i+1}.svg", link["label"], "13.4%", link["url"])
                    for i, link in enumerate(CONFIG["links"])])
    content += row([image("14-footer.svg", "Thanks for stopping by — let's build something that scales.")])
    content += """
<p align="center">
  Motion respects your reduced-motion preference. Metrics refresh daily; unavailable data is omitted.
  Streaks cover the loaded year. Ranks and trophies use local thresholds, not official GitHub ratings.
</p>

<p align="center">
  <a href="profile/README.md">How it works &amp; personalize</a> ·
  <a href="https://code-squid.com">Code Squid LLC</a> ·
  <a href="https://www.leadingedje.com/">Leading EDJE, Inc.</a>
</p>
"""
    (ROOT.parent / "README.md").write_text(content)


def validate_config():
    if len(CONFIG["roles"]) != 4 or len(CONFIG["about"]) != 4:
        raise ValueError("Expected four roles and four question/answer pairs")
    if len(CONFIG["tech_rings"]) != 3 or any(not ring["tools"] for ring in CONFIG["tech_rings"]):
        raise ValueError("Expected three non-empty tech rings")
    if len(CONFIG["projects"]) != 4 or len(CONFIG["platforms"]) != 4 or len(CONFIG["links"]) != 7:
        raise ValueError("Expected four projects, four coding platforms and seven links")


def main():
    WARNINGS.clear()
    validate_config()
    data = github_data()
    badges, sample_badges = achievements()
    photo, sample_avatar = avatar()
    # A failed daily refresh must not replace a previously verified snapshot.
    missing = []
    if data is None and (OUT / "04-stats.svg").exists():
        missing.append("GitHub metrics")
    if not badges and (OUT / "10-achievements.svg").exists():
        missing.append("achievements")
    if photo is None and (OUT / "01-header.svg").exists():
        missing.append("avatar")
    if missing:
        raise RuntimeError(f"Refresh aborted; unavailable {', '.join(missing)}. Existing cards unchanged.")
    header(data, photo, sample_avatar)
    about(photo)
    tech_stack()
    if data:
        stats(data)
        languages(data)
        streak(data)
        tetris(data)
        activity(data)
        trophies(data)
    if badges:
        achievement_cards(badges, sample_badges)
    platform_cards()
    projects()
    links_footer()
    readme(data is not None, bool(badges))
    print(f"Rendered {len(list(OUT.glob('*.svg')))} {'static' if STATIC else 'animated'} cards into {OUT}")
    if WARNINGS:
        print(f"{len(WARNINGS)} data-source warning(s); unavailable data is omitted, explicit demo data is labelled.")


if __name__ == "__main__":
    main()
