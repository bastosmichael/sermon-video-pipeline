#!/usr/bin/env python3
"""
STOMP-style kinetic typography for sermon MP3s + timestamped lyrics.

Dense word-cloud kinetic type: words type out in speech order and pack into a
tight multi-row / multi-column cloud that fills the frame (no sparse vertical
letter stacks, no long single-line sentences with empty black).

Outputs under the sermon directory:
  landscape/<stem>.mp4     — full landscape 1920x1080
  portrait/<stem>.mp4      — full portrait 1080x1920
  tiktok/<stem> Part N.mp4 — continuous ≤10 min high-intensity windows
  shorts/<stem> Part N.mp4 — continuous <3 min viral portrait clips
                             (strictly under 180s; controversial / loud / empowering)

Resumable unless --force. Marker: <stem>.stomp.v5.ok
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont

PACKAGE_DIR = Path(__file__).resolve().parent
ROOT = Path.cwd()  # media library root; jobs use --dir
STATE_DIR = Path.cwd() / ".sermon_video"
LOG_PATH = STATE_DIR / "kinetic.log"
PROGRESS_PATH = STATE_DIR / "kinetic_progress.json"
FAILED_PATH = STATE_DIR / "kinetic_failed.jsonl"

# Shorts must be STRICTLY under 3:00 (platforms reject 3:00 / 3:01).
# Target 179s so encoded length stays below 180 even with frame rounding.
SHORTS_MAX_SEC = 179.0
TIKTOK_MAX_SEC = 600.0

FONT_CANDIDATES = [
    PACKAGE_DIR / "fonts" / "Inter-Bold.ttf",
    PACKAGE_DIR / "fonts" / "Lora-Bold.ttf",
    PACKAGE_DIR / "fonts" / "CormorantGaramond-Bold.ttf",
    Path("/System/Library/Fonts/Supplemental/Arial Black.ttf"),
    Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    Path("/Library/Fonts/Arial Black.ttf"),
    Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
]

# Optional runtime override via --font-path
FONT_OVERRIDE: Optional[Path] = None

TOPIC_COLORS: Dict[str, Tuple[int, int, int]] = {
    "default": (255, 255, 255),
    "scripture": (255, 215, 0),
    "god": (255, 230, 160),
    "warfare": (255, 55, 55),
    "sin": (255, 90, 90),
    "judgment": (255, 150, 30),
    "salvation": (90, 200, 255),
    "gospel": (120, 220, 255),
    "love": (255, 140, 200),
    "family": (255, 170, 200),
    "power": (70, 255, 150),
    "hope": (160, 255, 160),
    "warning": (255, 190, 40),
    "holy": (255, 255, 255),
    "fire": (255, 95, 35),
}

# Runtime render palette (set via --bg-color). Text colors are auto-derived for
# maximum contrast against the background while staying professional.
RENDER_BG: Tuple[int, int, int] = (0, 0, 0)
ACTIVE_TOPIC_COLORS: Dict[str, Tuple[int, int, int]] = dict(TOPIC_COLORS)


def _clamp_byte(v: float) -> int:
    return max(0, min(255, int(round(v))))


def _rgb_to_hsl(r: int, g: int, b: int) -> Tuple[float, float, float]:
    rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
    mx, mn = max(rf, gf, bf), min(rf, gf, bf)
    lum = (mx + mn) / 2.0
    if mx == mn:
        return 0.0, 0.0, lum
    d = mx - mn
    s = d / (2.0 - mx - mn) if lum > 0.5 else d / (mx + mn)
    if mx == rf:
        h = (gf - bf) / d + (6.0 if gf < bf else 0.0)
    elif mx == gf:
        h = (bf - rf) / d + 2.0
    else:
        h = (rf - gf) / d + 4.0
    h /= 6.0
    return h, s, lum


def _hsl_to_rgb(h: float, s: float, lum: float) -> Tuple[int, int, int]:
    def hue2rgb(p: float, q: float, t: float) -> float:
        if t < 0:
            t += 1
        if t > 1:
            t -= 1
        if t < 1 / 6:
            return p + (q - p) * 6 * t
        if t < 1 / 2:
            return q
        if t < 2 / 3:
            return p + (q - p) * (2 / 3 - t) * 6
        return p

    if s == 0:
        v = _clamp_byte(lum * 255)
        return v, v, v
    q = lum * (1 + s) if lum < 0.5 else lum + s - lum * s
    p = 2 * lum - q
    r = hue2rgb(p, q, h + 1 / 3)
    g = hue2rgb(p, q, h)
    b = hue2rgb(p, q, h - 1 / 3)
    return _clamp_byte(r * 255), _clamp_byte(g * 255), _clamp_byte(b * 255)


def _rel_luminance(rgb: Tuple[int, int, int]) -> float:
    def chan(c: int) -> float:
        x = c / 255.0
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * chan(r) + 0.7152 * chan(g) + 0.0722 * chan(b)


def _contrast_ratio(a: Tuple[int, int, int], b: Tuple[int, int, int]) -> float:
    la, lb = _rel_luminance(a), _rel_luminance(b)
    lighter, darker = max(la, lb), min(la, lb)
    return (lighter + 0.05) / (darker + 0.05)


def complementary_primary(bg: Tuple[int, int, int]) -> Tuple[int, int, int]:
    """Opposite hue of bg, pushed to high-contrast professional text color."""
    h, s, _lum = _rgb_to_hsl(*bg)
    # Opposite hue; bias toward bright readable type on dark pastor bgs
    oh = (h + 0.5) % 1.0
    # Prefer light text on dark bgs and deep text on light bgs
    if _rel_luminance(bg) < 0.45:
        candidates = [
            _hsl_to_rgb(oh, min(1.0, max(0.55, s + 0.25)), 0.72),
            _hsl_to_rgb(oh, 0.85, 0.78),
            _hsl_to_rgb(oh, 0.65, 0.88),
            (255, 255, 255),
            (255, 245, 220),
            (220, 255, 250),
        ]
    else:
        candidates = [
            _hsl_to_rgb(oh, min(1.0, max(0.55, s + 0.2)), 0.22),
            _hsl_to_rgb(oh, 0.75, 0.18),
            (12, 12, 18),
            (20, 10, 30),
        ]
    best = max(candidates, key=lambda c: _contrast_ratio(c, bg))
    if _contrast_ratio(best, bg) < 4.5:
        best = (255, 255, 255) if _rel_luminance(bg) < 0.5 else (10, 10, 14)
    return best


def build_topic_palette(bg: Tuple[int, int, int]) -> Dict[str, Tuple[int, int, int]]:
    """
    Topic colors as high-contrast variants around the complementary primary.
    Each stays far from the background while remaining vivid for viral impact.
    """
    primary = complementary_primary(bg)
    ph, ps, pl = _rgb_to_hsl(*primary)
    bg_dark = _rel_luminance(bg) < 0.45

    def variant(hue_shift: float, sat: float, light: float) -> Tuple[int, int, int]:
        c = _hsl_to_rgb((ph + hue_shift) % 1.0, sat, light)
        if _contrast_ratio(c, bg) < 3.8:
            # Fall back toward pure complementary primary / white-black
            return primary if _contrast_ratio(primary, bg) >= 3.8 else (
                (255, 255, 255) if bg_dark else (15, 15, 20)
            )
        return c

    # Lightness band for readable type on this bg
    base_l = 0.78 if bg_dark else 0.22
    hot_l = 0.72 if bg_dark else 0.28
    cool_l = 0.80 if bg_dark else 0.20
    return {
        "default": primary,
        "holy": (255, 255, 255) if bg_dark else (18, 18, 24),
        "scripture": variant(0.08, 0.90, base_l),       # warm gold-ish
        "god": variant(0.05, 0.75, min(0.90, base_l + 0.08)),
        "warfare": variant(-0.05, 0.95, hot_l),          # hot red/orange side
        "sin": variant(-0.02, 0.92, hot_l),
        "judgment": variant(0.02, 0.95, hot_l),
        "fire": variant(0.00, 0.98, hot_l - 0.05),
        "salvation": variant(0.45, 0.85, cool_l),       # cool cyan side
        "gospel": variant(0.48, 0.80, cool_l),
        "love": variant(0.85, 0.80, base_l),
        "family": variant(0.88, 0.70, base_l),
        "power": variant(0.35, 0.90, cool_l),
        "hope": variant(0.30, 0.75, cool_l),
        "warning": variant(0.10, 0.95, hot_l),
    }


def set_render_palette(
    bg: Tuple[int, int, int],
    topic_colors: Optional[Dict[str, Tuple[int, int, int]]] = None,
) -> None:
    """Install background + topic colors for this process."""
    global RENDER_BG, ACTIVE_TOPIC_COLORS, _PARTICLE_CACHE, _FRAME_JPEG_CACHE
    RENDER_BG = (int(bg[0]), int(bg[1]), int(bg[2]))
    if topic_colors is not None:
        ACTIVE_TOPIC_COLORS = dict(TOPIC_COLORS)
        ACTIVE_TOPIC_COLORS.update(topic_colors)
        if "default" not in ACTIVE_TOPIC_COLORS:
            ACTIVE_TOPIC_COLORS["default"] = complementary_primary(RENDER_BG)
    elif RENDER_BG == (0, 0, 0):
        ACTIVE_TOPIC_COLORS = dict(TOPIC_COLORS)
    else:
        ACTIVE_TOPIC_COLORS = build_topic_palette(RENDER_BG)
    # Enforce minimum contrast for every topic color vs background
    fixed: Dict[str, Tuple[int, int, int]] = {}
    fallback = complementary_primary(RENDER_BG)
    for k, c in ACTIVE_TOPIC_COLORS.items():
        if _contrast_ratio(c, RENDER_BG) < 3.5:
            fixed[k] = fallback
        else:
            fixed[k] = c
    ACTIVE_TOPIC_COLORS = fixed
    # Bust size-keyed blank caches so new bg takes effect
    _PARTICLE_CACHE.clear()
    _FRAME_JPEG_CACHE.clear()
    # Pack cache is defined later in the module; clear if already created
    pack = globals().get("_PACK_CACHE")
    if isinstance(pack, dict):
        pack.clear()


def parse_rgb(s: str) -> Tuple[int, int, int]:
    """Parse 'R,G,B' or '#RRGGBB' into an RGB tuple."""
    s = s.strip()
    if s.startswith("#") and len(s) == 7:
        return int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16)
    parts = re.split(r"[,\s]+", s)
    if len(parts) != 3:
        raise ValueError(f"Expected R,G,B or #RRGGBB, got {s!r}")
    rgb = tuple(int(p) for p in parts)
    if any(c < 0 or c > 255 for c in rgb):
        raise ValueError(f"RGB out of range: {rgb}")
    return int(rgb[0]), int(rgb[1]), int(rgb[2])

TOPIC_KEYWORDS: List[Tuple[str, Sequence[str]]] = [
    (
        "warfare",
        (
            "devil", "satan", "demon", "demons", "principalities", "powers",
            "unclean spirit", "evil spirit", "legion", "hell", "hades",
            "lucifer", "adversary", "witchcraft", "occult", "possessed",
            "exorc", "serpent",
        ),
    ),
    (
        "sin",
        (
            "sin", "sins", "sinner", "iniquity", "transgression", "lust",
            "adultery", "fornication", "pornograph", "homosexual", "sodomy",
            "abortion", "murder", "idolatry", "hypocrisy", "backslid",
            "rebellion", "wickedness", "immoral", "bitterness", "bitter",
        ),
    ),
    (
        "judgment",
        (
            "judgment", "judgement", "wrath", "condemn", "punish", "damnation",
            "lake of fire", "second death", "accountable", "rebuke", "chasten",
            "curse", "woe",
        ),
    ),
    ("fire", ("fire", "burn", "flame", "furnace", "brimstone", "consuming fire")),
    (
        "salvation",
        (
            "salvation", "saved", "saviour", "savior", "redeem", "born again",
            "calvary", "cross", "blood of christ", "washed", "forgiven",
            "repent", "conversion", "grace", "mercy",
        ),
    ),
    (
        "gospel",
        (
            "gospel", "good news", "evangel", "soul win", "witness",
            "missionary", "preach", "great commission",
        ),
    ),
    (
        "scripture",
        (
            "bible", "scripture", "chapter", "verse", "genesis", "exodus",
            "psalm", "proverb", "isaiah", "matthew", "mark", "luke", "john",
            "acts", "romans", "corinthians", "galatians", "ephesians",
            "philippians", "colossians", "thessalonians", "timothy", "titus",
            "hebrews", "james", "peter", "jude", "revelation", "job ",
            "daniel", "thus saith",
        ),
    ),
    (
        "god",
        (
            "god ", "lord ", "jesus", "christ", "holy ghost", "holy spirit",
            "father", "son of god", "almighty", "jehovah",
        ),
    ),
    ("love", ("love", "charity", "compassion", "kindness", "forgive", "merciful")),
    (
        "family",
        (
            "family", "marriage", "husband", "wife", "mother", "father",
            "children", "parent", "home", "son", "daughter",
        ),
    ),
    (
        "power",
        (
            "power", "authority", "anoint", "victory", "overcome", "triumph",
            "strength", "mighty", "boldness", "courage",
        ),
    ),
    (
        "hope",
        (
            "hope", "heaven", "eternal", "everlasting", "promise", "peace",
            "rest", "comfort", "joy", "rejoice",
        ),
    ),
    (
        "warning",
        (
            "warning", "beware", "careful", "danger", "deceive", "deception",
            "false", "compromise", "lukewarm", "apostasy", "falling away",
        ),
    ),
]

INTENSITY_KEYWORDS: Sequence[Tuple[str, float]] = [
    (r"\b(devil|satan|demon|hell|damnation|lake of fire)\b", 3.5),
    (r"\b(homosexual|sodomy|abortion|pornograph|adulter|bitter)\w*\b", 3.2),
    (r"\b(blood|crucif|calvary|cross)\b", 2.5),
    (r"\b(judgment|wrath|condemn|rebuke|chasten)\w*\b", 2.8),
    (r"\b(repent|born again|salvation|saved)\b", 2.2),
    (r"\b(power|authority|anoint|fasting|pray)\w*\b", 2.0),
    (r"\b(false|deceiv|hypocris|compromise|lukewarm)\w*\b", 2.6),
    (r"\b(hell|fire|burn|brimstone)\b", 3.0),
    (r"\b(jesus|christ|holy ghost|holy spirit)\b", 1.4),
    (r"\b(amen|hallelujah|glory)\b", 1.5),
    (r"[!]{1,}", 1.2),
    (r"\b(look up here|listen|hear me|pay attention|don't miss)\b", 2.0),
    (r"\b(you need|you must|you've got to|you will)\b", 1.6),
    # empowering / viral energy
    (r"\b(victory|overcome|triumph|conquer|champion|warrior)\w*\b", 2.4),
    (r"\b(bold|courage|stand up|rise up|get up|wake up)\b", 2.2),
    (r"\b(freedom|free|breakthrough|deliver|set free)\w*\b", 2.3),
    (r"\b(shout|praise|worship|glory to god|hallelujah)\b", 1.8),
    (r"\b(never give up|don't quit|keep going|press on)\b", 2.1),
]

# Optional extras enabled via KINETIC_INSPIRE_BOOST=1 (leadership / purpose content)
INSPIRE_INTENSITY_KEYWORDS: Sequence[Tuple[str, float]] = [
    (r"\b(inspire|inspiring|motivat|purpose|legacy|vision|dream)\w*\b", 3.0),
    (r"\b(lead|leader|leadership)\b", 2.2),
    (r"\b(do the hard thing|hard thing|discipline|courage)\b", 3.2),
    (r"\b(never give up|don't quit|keep going|press on|resilien)\w*\b", 3.0),
    (r"\b(breakthrough|transform|innovate|build|ship it)\w*\b", 2.4),
    (r"\b(veteran|marine|service|semper|military)\w*\b", 2.0),
    (r"\b(wealth|steward|generosity|impact|integrity|honor)\w*\b", 2.0),
    (r"\b(web3|blockchain|startup|cto|engineer)\w*\b", 1.5),
]


def enable_inspire_intensity_boost() -> None:
    """Layer inspire/leadership keywords into intensity scoring (idempotent)."""
    global INTENSITY_KEYWORDS
    existing = " ".join(p for p, _ in INTENSITY_KEYWORDS)
    if "do the hard thing" in existing and "inspire|inspiring" in existing:
        return
    INTENSITY_KEYWORDS = list(INTENSITY_KEYWORDS) + list(INSPIRE_INTENSITY_KEYWORDS)


# Dense word-cloud layout modes (no sparse vertical letter stacks)
MODES = (
    "cloud",        # default dense LTR wrap that fills the frame
    "cloud_stack",  # prefer 1–2 words per row (taller block)
    "cloud_pair",   # pair words side-by-side, stack pairs
    "stomp",        # impact: last word huge, rest packed above
)

# Keep clouds readable: sliding window of recent words for long lines
MAX_CLOUD_WORDS = 12
# Prefer short rows so text fills height as well as width
MAX_WORDS_PER_ROW_LANDSCAPE = 4
MAX_WORDS_PER_ROW_PORTRAIT = 3

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "of", "to", "in", "on", "for",
    "is", "are", "was", "were", "be", "been", "am", "i", "you", "we", "he",
    "she", "it", "they", "that", "this", "with", "as", "at", "by", "from",
    "not", "so", "if", "do", "does", "did", "have", "has", "had", "my",
    "your", "our", "his", "her", "their", "me", "him", "them", "us",
}


@dataclass
class LyricLine:
    start: float
    end: float
    text: str
    topic: str = "default"
    score: float = 0.0


@dataclass
class JobResult:
    stem: str
    status: str
    outputs: List[str] = field(default_factory=list)
    error: str = ""
    seconds: float = 0.0


def log(msg: str) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    line = f"{datetime.now(timezone.utc).isoformat()} {msg}"
    print(line, flush=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_progress() -> dict:
    if PROGRESS_PATH.exists():
        try:
            return json.loads(PROGRESS_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"completed": {}, "started_at": None}


def save_progress(progress: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    progress["updated_at"] = datetime.now(timezone.utc).isoformat()
    PROGRESS_PATH.write_text(json.dumps(progress, indent=2), encoding="utf-8")


def find_font() -> Path:
    if FONT_OVERRIDE is not None and FONT_OVERRIDE.exists():
        return FONT_OVERRIDE
    for p in FONT_CANDIDATES:
        if p.exists():
            return p
    raise FileNotFoundError("No suitable font found")


def set_font_override(path: Optional[Path]) -> None:
    global FONT_OVERRIDE
    FONT_OVERRIDE = path


def parse_ts(token: str) -> float:
    token = token.strip().strip("[]")
    parts = token.split(":")
    if len(parts) == 2:
        m, s = parts
        return int(m) * 60 + float(s)
    if len(parts) == 3:
        h, m, s = parts
        return int(h) * 3600 + int(m) * 60 + float(s)
    return float(token)


def classify_topic(text: str) -> str:
    t = f" {text.lower()} "
    scores: dict[str, float] = {}
    for topic, kws in TOPIC_KEYWORDS:
        score = 0.0
        for kw in kws:
            if kw in t:
                score += 1.0 + 0.25 * t.count(kw)
        if score:
            scores[topic] = score
    if not scores:
        return "default"
    return max(scores.items(), key=lambda x: x[1])[0]


def intensity_score(text: str) -> float:
    t = text.lower()
    score = 0.5
    for pattern, weight in INTENSITY_KEYWORDS:
        hits = re.findall(pattern, t, flags=re.I)
        if hits:
            score += weight * len(hits)
    words = text.split()
    if 3 <= len(words) <= 12 and score > 1.0:
        score *= 1.25
    if sum(1 for w in words if w.isupper() and len(w) > 2) >= 2:
        score += 1.0
    return score


def parse_lyrics(path: Path) -> List[LyricLine]:
    raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    entries: List[Tuple[float, str]] = []
    for line in raw:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^\[(\d{1,2}:\d{2}(?:\.\d{1,3})?)\]\s*(.*)$", line)
        if not m:
            continue
        start = parse_ts(m.group(1))
        text = re.sub(r"\s+", " ", m.group(2)).strip()
        if not text:
            continue
        entries.append((start, text))
    lines: List[LyricLine] = []
    for i, (start, text) in enumerate(entries):
        if i + 1 < len(entries):
            end = entries[i + 1][0]
        else:
            end = start + max(2.5, min(8.0, 0.35 * len(text.split()) + 1.0))
        if end <= start:
            end = start + 2.0
        # Match standard Fisher / viral-sample lyric windows
        if end - start > 12.0:
            end = start + min(8.0, max(3.0, 0.4 * len(text.split())))
        topic = classify_topic(text)
        score = intensity_score(text)
        lines.append(LyricLine(start=start, end=end, text=text, topic=topic, score=score))
    return lines


def choose_mode(line: LyricLine, index: int) -> str:
    """Pick a dense word-cloud layout mode for this line."""
    words = line.text.split()
    n = len(words)
    # High intensity / short punch → stomp impact
    if line.score >= 2.5 and n <= 8:
        return "stomp"
    if line.score >= 2.0 and 1 <= n <= 4:
        return "stomp"
    # Very short phrases stack tall to fill the frame
    if n <= 4:
        return "cloud_stack"
    # Medium lines: pair layout fills both axes
    if n <= 8 and index % 3 == 0:
        return "cloud_pair"
    cycle = ("cloud", "cloud_stack", "cloud", "cloud_pair", "cloud")
    return cycle[index % len(cycle)]


def stable_rng(*parts: object) -> random.Random:
    h = hashlib.md5("|".join(str(p) for p in parts).encode()).hexdigest()
    return random.Random(int(h[:12], 16))


# Cache solid backgrounds keyed by (width, height, bg_rgb)
_PARTICLE_CACHE: Dict[Tuple, Image.Image] = {}


def make_particle_bg(
    width: int,
    height: int,
    seed: int = 0,
    n: int = 0,
) -> Image.Image:
    """Solid background (RENDER_BG). Particles disabled for throughput."""
    # Key by size + bg color (must copy — callers draw text onto it)
    bucket = (width, height, RENDER_BG)
    cached = _PARTICLE_CACHE.get(bucket)
    if cached is not None:
        return cached.copy()
    img = Image.new("RGB", (width, height), RENDER_BG)
    if len(_PARTICLE_CACHE) < 16:
        _PARTICLE_CACHE[bucket] = img.copy()
    return img


def fit_font_size(
    draw: ImageDraw.ImageDraw,
    text: str,
    font_path: Path,
    max_width: int,
    max_height: int,
    start: int,
    min_size: int = 28,
) -> ImageFont.FreeTypeFont:
    size = start
    while size >= min_size:
        font = ImageFont.truetype(str(font_path), size)
        bbox = draw.textbbox((0, 0), text, font=font)
        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if w <= max_width and h <= max_height:
            return font
        size -= 4
    return ImageFont.truetype(str(font_path), min_size)


def draw_text_centered(
    base: Image.Image,
    text: str,
    font: ImageFont.FreeTypeFont,
    color: Tuple[int, int, int],
    cx: Optional[int] = None,
    cy: Optional[int] = None,
    anchor: str = "mm",
) -> None:
    draw = ImageDraw.Draw(base)
    w, h = base.size
    if cx is None:
        cx = w // 2
    if cy is None:
        cy = h // 2
    # light glow (2 passes — cheaper than 6)
    glow = tuple(max(0, c // 5) for c in color)
    draw.text((cx + 1, cy + 1), text, font=font, fill=glow, anchor=anchor)
    draw.text((cx, cy), text, font=font, fill=color, anchor=anchor)


def _word_size_weight(word: str, is_last: bool, emphasize_last: bool) -> float:
    """Relative size weight for cloud packing."""
    clean = re.sub(r"[^A-Za-z0-9']", "", word).lower()
    if is_last and emphasize_last:
        return 1.55
    if clean in STOPWORDS:
        return 0.72
    if len(clean) >= 8:
        return 1.2
    if clean.isupper() and len(clean) > 2:
        return 1.35
    if clean.endswith("!"):
        return 1.3
    return 1.0


# ---- Performance caches (fonts + pack layouts are reused across frames) ----
_FONT_CACHE: Dict[Tuple[str, int], ImageFont.FreeTypeFont] = {}
_PACK_CACHE: Dict[Tuple, List[List[Tuple[str, ImageFont.FreeTypeFont, int, int]]]] = {}
_MEASURE_CACHE: Dict[Tuple[str, int, str], Tuple[int, int]] = {}


def _get_font(font_path: Path, size: int) -> ImageFont.FreeTypeFont:
    key = (str(font_path), int(size))
    f = _FONT_CACHE.get(key)
    if f is None:
        f = ImageFont.truetype(str(font_path), int(size))
        if len(_FONT_CACHE) < 512:
            _FONT_CACHE[key] = f
    return f


def _measure(text: str, font: ImageFont.FreeTypeFont) -> Tuple[int, int]:
    key = (text, int(getattr(font, "size", 0)), str(id(font)))
    hit = _MEASURE_CACHE.get(key)
    if hit is not None:
        return hit
    # textbbox needs a Draw; reuse a tiny static image
    if not hasattr(_measure, "_draw"):
        _measure._draw = ImageDraw.Draw(Image.new("RGB", (4, 4)))  # type: ignore[attr-defined]
    bb = _measure._draw.textbbox((0, 0), text, font=font)  # type: ignore[attr-defined]
    out = (bb[2] - bb[0], bb[3] - bb[1])
    if len(_MEASURE_CACHE) < 8000:
        _MEASURE_CACHE[key] = out
    return out


def _approx_word_size(word: str, sz: int, font_path: Optional[Path] = None) -> Tuple[int, int]:
    """Fast width/height estimate. Serif display fonts (Cormorant etc.) need a wider factor."""
    name = (font_path.name if font_path else "").lower()
    # Arial Black–ish ~0.62; elegant serifs are wider and look sparse if underestimated
    if any(k in name for k in ("cormorant", "garamond", "lora", "palatino", "georgia", "times")):
        factor = 0.58  # slightly tight so packer chooses denser / larger sizes
    else:
        factor = 0.62
    w = max(1, int(len(word) * sz * factor))
    h = int(sz * 1.02)
    return w, h


def _pack_cloud_rows(
    words: List[str],
    mode: str,
    width: int,
    height: int,
    font_path: Path,
    emphasize_last: bool,
) -> List[List[Tuple[str, ImageFont.FreeTypeFont, int, int]]]:
    """
    Pack words into rows that fill the frame.

    Returns rows of (text, font, word_w, word_h).
    Uses approx metrics for search, then one exact measure pass.
    Results are cached — progressive typing reuses prior packs.
    """
    if not words:
        return []

    cache_key = (tuple(words), mode, width, height, str(font_path), emphasize_last)
    cached = _PACK_CACHE.get(cache_key)
    if cached is not None:
        return cached

    portrait = height > width
    if mode == "cloud_stack":
        default_mpr = 1 if len(words) <= 8 else 2
    elif mode == "cloud_pair":
        default_mpr = 2
    elif mode == "stomp":
        default_mpr = 2 if portrait else 3
    else:
        if portrait:
            default_mpr = 2 if len(words) <= 10 else 3
        else:
            default_mpr = 3 if len(words) <= 10 else 4

    max_w = int(width * 0.96)
    max_h = int(height * 0.90)
    # Tight inter-word / inter-row gaps — avoids sparse “floating” type
    h_gap_ratio = 0.055
    v_gap_ratio = 0.06
    base_hi = 280 if width >= 1600 else (240 if not portrait else 220)
    base_lo = 26

    weights = [
        _word_size_weight(w, is_last=(i == len(words) - 1), emphasize_last=emphasize_last)
        for i, w in enumerate(words)
    ]

    def try_pack_approx(base: int, max_per_row: int) -> Optional[Tuple[List[List[Tuple[str, int, int, int]]], int, int]]:
        """Returns rows of (text, size, approx_w, approx_h), block_w, block_h."""
        sizes = [max(20, int(base * wt)) for wt in weights]
        # Cap any single word to frame width (approx)
        for i, w in enumerate(words):
            while sizes[i] > 16:
                ww, _ = _approx_word_size(w, sizes[i], font_path)
                if ww <= max_w * 0.96:
                    break
                sizes[i] -= 4

        rows: List[List[Tuple[str, int, int, int]]] = []
        cur: List[Tuple[str, int, int, int]] = []
        cur_w = 0
        for w, sz in zip(words, sizes):
            ww, wh = _approx_word_size(w, sz, font_path)
            gap = int(sz * h_gap_ratio) if cur else 0
            if cur and (len(cur) >= max_per_row or cur_w + gap + ww > max_w):
                rows.append(cur)
                cur = []
                cur_w = 0
                gap = 0
            cur.append((w, sz, ww, wh))
            cur_w += gap + ww
        if cur:
            rows.append(cur)

        block_h = 0
        block_w = 0
        for ri, row in enumerate(rows):
            row_h = max(h for _, _, _, h in row)
            row_w = sum(w for _, _, w, _ in row)
            if len(row) > 1:
                avg_sz = sum(s for _, s, _, _ in row) / len(row)
                row_w += int(avg_sz * h_gap_ratio) * (len(row) - 1)
            block_w = max(block_w, row_w)
            block_h += row_h
            if ri > 0:
                avg = sum(s for _, s, _, _ in row) / max(1, len(row))
                block_h += int(avg * v_gap_ratio)
        if block_w <= max_w and block_h <= max_h:
            return rows, block_w, block_h
        return None

    def best_for_mpr(max_per_row: int) -> Optional[Tuple[list, int, int, int]]:
        lo, hi = base_lo, base_hi
        best: Optional[Tuple[list, int, int, int]] = None
        while lo <= hi:
            mid = (lo + hi) // 2
            packed = try_pack_approx(mid, max_per_row)
            if packed is not None:
                rows, bw, bh = packed
                best = (rows, bw, bh, mid)
                lo = mid + 1
            else:
                hi = mid - 1
        return best

    candidates: List[Tuple[list, int, int, int, int]] = []
    mpr_options = sorted({default_mpr, 2, min(3, max(1, len(words)))}, reverse=True)
    # Skip pure 1-word columns unless phrase is very short (fills width poorly)
    if len(words) <= 4:
        mpr_options.append(1)
    for mpr in mpr_options:
        if mpr < 1:
            continue
        hit = best_for_mpr(mpr)
        if hit:
            rows, bw, bh, base = hit
            candidates.append((rows, bw, bh, base, mpr))

    if not candidates:
        f = _get_font(font_path, 24)
        result = [[(w, f, *_measure(w, f))] for w in words]
        if len(_PACK_CACHE) < 4000:
            _PACK_CACHE[cache_key] = result
        return result

    def score(c: Tuple[list, int, int, int, int]) -> float:
        _rows, bw, bh, base, mpr = c
        hf = min(1.0, bh / max(1, max_h))
        wf = min(1.0, bw / max(1, max_w))
        balance = min(hf, wf) / max(hf, wf, 0.01)
        coverage = hf * wf
        skinny = 0.0
        if wf < 0.50 and hf > 0.45:
            skinny -= 2.0
        if hf < 0.40 and wf > 0.70:
            skinny -= 1.2
        pref = 0.25 if mpr == 2 else (0.1 if mpr == 3 else 0.0)
        return coverage * 6.0 + balance * 2.0 + base / 250.0 + skinny + pref

    best_rows_approx, _, _, _, _ = max(candidates, key=score)

    # Exact measure + real fonts for the winning layout only
    final_rows: List[List[Tuple[str, ImageFont.FreeTypeFont, int, int]]] = []
    for row in best_rows_approx:
        final_row = []
        for text, sz, _aw, _ah in row:
            f = _get_font(font_path, sz)
            ww, wh = _measure(text, f)
            # If exact width overflows, shrink a couple steps
            while ww > max_w * 0.98 and sz > 16:
                sz -= 2
                f = _get_font(font_path, sz)
                ww, wh = _measure(text, f)
            final_row.append((text, f, ww, wh))
        final_rows.append(final_row)

    if len(_PACK_CACHE) < 4000:
        _PACK_CACHE[cache_key] = final_rows
    return final_rows


def render_word_cloud(
    words_shown: List[str],
    width: int,
    height: int,
    font_path: Path,
    color: Tuple[int, int, int],
    seed: int = 0,
    mode: str = "cloud",
    partial_suffix: str = "",
) -> Image.Image:
    """
    Dense word-cloud layout: words pack LTR / top-down filling the frame.
    partial_suffix is optional mid-word typing on the last word.
    """
    img = make_particle_bg(width, height, seed)
    if not words_shown and not partial_suffix:
        return img

    display = list(words_shown)
    if partial_suffix:
        if display:
            # replace last full word with partial typing of next, or extend
            display = display + [partial_suffix]
        else:
            display = [partial_suffix]

    # Sliding window so long sentences stay large & followable
    if len(display) > MAX_CLOUD_WORDS:
        display = display[-MAX_CLOUD_WORDS:]

    emphasize = mode == "stomp"
    # Stomp: pack all-but-last as cloud, last word huge below
    if mode == "stomp" and len(display) >= 2:
        head = display[:-1]
        last = display[-1].upper()
        rows = _pack_cloud_rows(head, "cloud", width, height, font_path, emphasize_last=False)
        draw = ImageDraw.Draw(img)
        # Measure head block — tight gaps (same as main cloud)
        h_gap_ratio, v_gap_ratio = 0.055, 0.06
        row_metrics = []
        block_h = 0
        block_w = 0
        for ri, row in enumerate(rows):
            row_h = max(h for _, _, _, h in row) if row else 0
            row_w = sum(w for _, _, w, _ in row)
            if len(row) > 1:
                avg_sz = sum(f.size for _, f, _, _ in row) / len(row)
                row_w += int(avg_sz * h_gap_ratio) * (len(row) - 1)
            gap_v = int((sum(f.size for _, f, _, _ in row) / max(1, len(row))) * v_gap_ratio) if ri else 0
            row_metrics.append((row, row_w, row_h, gap_v))
            block_w = max(block_w, row_w)
            block_h += row_h + gap_v

        last_font = fit_font_size(
            draw, last, font_path,
            int(width * 0.92), int(height * 0.34),
            140 if width > 1200 else 108, min_size=36,
        )
        lw, lh = _measure(last, last_font)
        total_h = block_h + int(lh * 0.25) + lh
        y = max(int(height * 0.08), (height - total_h) // 2)
        # Slightly dimmer prior words; keep high contrast vs bg
        if sum(color) > 600:
            muted = tuple(max(0, c - 35) for c in color)
        else:
            muted = tuple(min(255, c + 28) for c in color)
        for row, row_w, row_h, gap_v in row_metrics:
            y += gap_v
            x = (width - row_w) // 2
            for wi, (text, font, ww, wh) in enumerate(row):
                if wi:
                    avg_sz = font.size
                    x += int(avg_sz * h_gap_ratio)
                cx = x + ww // 2
                cy = y + row_h // 2
                draw_text_centered(img, text, font, muted, cx, cy)
                x += ww
            y += row_h
        y += int(lh * 0.25)
        draw_text_centered(img, last, last_font, color, width // 2, y + lh // 2)
        return img

    rows = _pack_cloud_rows(display, mode, width, height, font_path, emphasize_last=emphasize)
    if not rows:
        return img

    h_gap_ratio, v_gap_ratio = 0.055, 0.06
    row_metrics = []
    block_h = 0
    block_w = 0
    for ri, row in enumerate(rows):
        row_h = max(h for _, _, _, h in row) if row else 0
        row_w = sum(w for _, _, w, _ in row)
        if len(row) > 1:
            avg_sz = sum(f.size for _, f, _, _ in row) / len(row)
            row_w += int(avg_sz * h_gap_ratio) * (len(row) - 1)
        gap_v = 0
        if ri:
            avg = sum(f.size for _, f, _, _ in row) / max(1, len(row))
            gap_v = int(avg * v_gap_ratio)
        row_metrics.append((row, row_w, row_h, gap_v))
        block_w = max(block_w, row_w)
        block_h += row_h + gap_v

    # Center block; slight upper bias on portrait for TikTok safe area
    y0 = (height - block_h) // 2
    if height > width:
        y0 = max(int(height * 0.12), int(height * 0.42 - block_h / 2))

    y = y0
    for row, row_w, row_h, gap_v in row_metrics:
        y += gap_v
        x = (width - row_w) // 2
        for wi, (text, font, ww, wh) in enumerate(row):
            if wi:
                x += int(font.size * h_gap_ratio)
            # Current (last) word full color; older slightly muted toward bg
            is_last = (row is row_metrics[-1][0] and wi == len(row) - 1)
            col = color
            if not is_last and len(display) > 3:
                if sum(color) > 400:
                    col = tuple(max(0, min(255, int(c * 0.88))) for c in color)
                else:
                    col = tuple(max(0, min(255, int(c * 1.12 + 12))) for c in color)
            draw_text_centered(img, text, font, col, x + ww // 2, y + row_h // 2)
            x += ww
        y += row_h
    return img


# Cache rendered JPEG bytes for identical word-cloud frames (big win across lines)
_FRAME_JPEG_CACHE: Dict[Tuple, bytes] = {}


def build_line_frames(
    line: LyricLine,
    index: int,
    width: int,
    height: int,
    font_path: Path,
    out_dir: Path,
    img_counter: List[int],
    max_type_steps: int = 4,
) -> List[Tuple[Path, float]]:
    """
    Generate dense word-cloud frames for one lyric line.

    Words reveal one-by-one across the full lyric window so on-screen type
    tracks the speaker (weighted by word length as a speech-time proxy).
    """
    clips: List[Tuple[Path, float]] = []
    mode = choose_mode(line, index)
    color = ACTIVE_TOPIC_COLORS.get(line.topic, ACTIVE_TOPIC_COLORS["default"])
    # Never let text wash out on the background (e.g. white-on-cream)
    if _contrast_ratio(color, RENDER_BG) < 3.5:
        color = complementary_primary(RENDER_BG)
    text = line.text.strip()
    dur = max(0.3, line.end - line.start)

    def save_jpeg_bytes(data: bytes) -> Path:
        i = img_counter[0]
        img_counter[0] += 1
        path = out_dir / f"f_{i:05d}.jpg"
        path.write_bytes(data)
        return path

    def render_to_jpeg(words_k: List[str]) -> bytes:
        key = (tuple(words_k), mode, width, height, color, str(font_path), RENDER_BG)
        hit = _FRAME_JPEG_CACHE.get(key)
        if hit is not None:
            return hit
        img = render_word_cloud(
            words_k, width, height, font_path, color, seed=0, mode=mode
        )
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=82, optimize=False)
        data = buf.getvalue()
        if len(_FRAME_JPEG_CACHE) < 3000:
            _FRAME_JPEG_CACHE[key] = data
        return data

    words = text.split()
    if not words:
        img = make_particle_bg(width, height)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80, optimize=False)
        clips.append((save_jpeg_bytes(buf.getvalue()), dur))
        return clips

    # Standard Fisher / viral-sample typing: a few progressive steps over ~70%
    # of the lyric window, then hold the full phrase (not max-coverage WIC hacks).
    n = len(words)
    if dur < 1.6 or n <= 3:
        step_counts = [n]
    else:
        max_steps = max(1, min(max_type_steps, n))
        if n <= max_steps:
            step_counts = list(range(1, n + 1))
        else:
            step_counts = sorted(set(
                max(1, int(round(i * (n - 1) / max(1, max_steps - 1))) + 1)
                for i in range(max_steps)
            ))
            if step_counts[-1] != n:
                step_counts.append(n)

    type_budget = dur * 0.70
    hold = dur - type_budget
    step_dur = type_budget / max(1, len(step_counts))

    last_data = b""
    for k in step_counts:
        last_data = render_to_jpeg(words[:k])
        clips.append((save_jpeg_bytes(last_data), step_dur))

    if hold > 0.05 and last_data:
        clips.append((save_jpeg_bytes(last_data), hold))

    return clips


def blank_clip(width: int, height: int, out_dir: Path, img_counter: List[int], seed: int = 0) -> Path:
    img = make_particle_bg(width, height, seed, n=28)
    i = img_counter[0]
    img_counter[0] += 1
    path = out_dir / f"f_{i:05d}.jpg"
    img.save(path, format="JPEG", quality=85, optimize=False)
    return path


def build_timeline_images(
    lines: List[LyricLine],
    duration: float,
    width: int,
    height: int,
    font_path: Path,
    title: str,
    out_dir: Path,
    time_origin: float = 0.0,
    max_type_steps: int = 3,
) -> List[Tuple[Path, float]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    clips: List[Tuple[Path, float]] = []
    cursor = 0.0
    img_counter = [0]

    # Title stomp card — dense cloud of title words (use high-contrast primary, never hardcoded white)
    if title and time_origin == 0.0:
        seed = 1
        t_words = title.upper().split()
        t_budget = 2.0
        steps = [t_words[:k] for k in range(1, len(t_words) + 1)] or [[title.upper()]]
        sd = t_budget / max(1, len(steps))
        title_color = ACTIVE_TOPIC_COLORS.get("default", complementary_primary(RENDER_BG))
        if _contrast_ratio(title_color, RENDER_BG) < 3.5:
            title_color = complementary_primary(RENDER_BG)
        for s in steps:
            img = render_word_cloud(s, width, height, font_path, title_color, seed=seed, mode="stomp")
            i = img_counter[0]
            img_counter[0] += 1
            path = out_dir / f"f_{i:05d}.jpg"
            img.save(path, format="JPEG", quality=88, optimize=False)
            clips.append((path, sd))
        if clips:
            p, d = clips[-1]
            clips[-1] = (p, d + 0.8)
        cursor = sum(d for _, d in clips)

    for idx, ln in enumerate(lines):
        start = ln.start - time_origin
        end = ln.end - time_origin
        if end <= 0 or start >= duration:
            continue
        start = max(0.0, start)
        end = min(duration, end)
        if end <= start:
            continue

        if start > cursor + 0.03:
            bp = blank_clip(width, height, out_dir, img_counter, seed=idx + 3)
            clips.append((bp, start - cursor))
            cursor = start
        elif start < cursor:
            # shift line into current cursor by mutating a copy
            overlap = cursor - start
            ln = LyricLine(
                start=ln.start + overlap,
                end=ln.end,
                text=ln.text,
                topic=ln.topic,
                score=ln.score,
            )
            start = cursor
            end = min(duration, ln.end - time_origin)
            if end <= start:
                continue

        # Temporarily set line window to local [start,end] duration
        local = LyricLine(start=0.0, end=end - start, text=ln.text, topic=ln.topic, score=ln.score)
        line_clips = build_line_frames(
            local, idx, width, height, font_path, out_dir, img_counter, max_type_steps=max_type_steps
        )
        # scale durations to exact remain if needed
        total_d = sum(d for _, d in line_clips)
        remain = end - cursor
        if total_d > 0 and abs(total_d - remain) > 0.05:
            scale = remain / total_d
            line_clips = [(p, d * scale) for p, d in line_clips]
        clips.extend(line_clips)
        cursor = end

    if cursor < duration - 0.05:
        bp = blank_clip(width, height, out_dir, img_counter, seed=999)
        clips.append((bp, duration - cursor))

    return clips


def write_concat_list(clips: List[Tuple[Path, float]], list_path: Path) -> None:
    lines = ["ffconcat version 1.0"]
    for path, dur in clips:
        p = path.resolve().as_posix().replace("'", r"'\''")
        lines.append(f"file '{p}'")
        lines.append(f"duration {max(0.04, dur):.3f}")
    if clips:
        p = clips[-1][0].resolve().as_posix().replace("'", r"'\''")
        lines.append(f"file '{p}'")
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def has_videotoolbox() -> bool:
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True
        )
    except FileNotFoundError:
        return False
    return "h264_videotoolbox" in (r.stdout or "")


def encode_concat(
    concat_list: Path,
    audio: Path,
    out_path: Path,
    duration: float,
    bitrate: str = "6M",
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".partial.mp4")
    if tmp.exists():
        tmp.unlink()

    vt = has_videotoolbox()
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", str(concat_list),
        "-i", str(audio),
        "-t", f"{duration:.3f}",
        "-map", "0:v", "-map", "1:a",
        "-r", "30", "-pix_fmt", "yuv420p",
    ]
    if vt:
        cmd += ["-c:v", "h264_videotoolbox", "-b:v", bitrate, "-allow_sw", "1"]
    else:
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
    cmd += [
        "-c:a", "aac", "-b:a", "192k",
        "-shortest", "-movflags", "+faststart",
        str(tmp),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 and vt:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(concat_list),
            "-i", str(audio),
            "-t", f"{duration:.3f}",
            "-map", "0:v", "-map", "1:a",
            "-r", "30", "-pix_fmt", "yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest", "-movflags", "+faststart",
            str(tmp),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg encode failed: {proc.stderr[-2000:]}")
    tmp.replace(out_path)


def render_full_variant(
    audio: Path,
    lines: List[LyricLine],
    duration: float,
    out_path: Path,
    width: int,
    height: int,
    font_path: Path,
    title: str,
    work: Path,
    max_type_steps: int = 3,
) -> None:
    frames_dir = work / f"frames_{out_path.stem}"
    if frames_dir.exists():
        shutil.rmtree(frames_dir)
    clips = build_timeline_images(
        lines=lines,
        duration=duration,
        width=width,
        height=height,
        font_path=font_path,
        title=title,
        out_dir=frames_dir,
        max_type_steps=max_type_steps,
    )
    concat_list = work / f"{out_path.stem}.ffconcat"
    write_concat_list(clips, concat_list)
    encode_concat(concat_list, audio, out_path, duration)


def _score_window(lines: List[LyricLine], t: float, w_end: float) -> Tuple[float, int, float]:
    """Return (density_score, line_count, peak_line_score) for a continuous window."""
    score = 0.0
    count = 0
    peak = 0.0
    for ln in lines:
        if ln.end <= t or ln.start >= w_end:
            continue
        a = max(ln.start, t)
        b = min(ln.end, w_end)
        if b <= a:
            continue
        overlap = (b - a) / max(0.01, ln.end - ln.start)
        s = ln.score * (0.5 + 0.5 * overlap)
        score += s
        count += 1
        if ln.score > peak:
            peak = ln.score
    if count <= 0:
        return 0.0, 0, 0.0
    dens = score / max(1, count)
    dens += 0.02 * min(count, 80)   # talking density
    dens += 0.35 * peak             # controversy peak
    dens += 0.001 * score           # total heat in window
    return dens, count, peak


def _snap_window(
    lines: List[LyricLine], start: float, end: float, total_end: float, window_sec: float
) -> Tuple[float, float]:
    """Align start to a nearby lyric start for a cleaner open."""
    for ln in lines:
        if abs(ln.start - start) <= 2.0 and ln.start >= 0:
            shift = ln.start - start
            start = ln.start
            end = min(total_end, end + shift)
            break
    if end - start > window_sec:
        end = start + window_sec
    if end > total_end:
        end = total_end
        start = max(0.0, end - window_sec)
    return start, end


def select_tiktok_windows(
    lines: List[LyricLine],
    audio_duration: float = 0.0,
    window_sec: float = 600.0,
    step_sec: float = 15.0,
    min_relative_score: float = 0.52,
    max_clips: int = 12,
    min_gap_sec: float = 45.0,
    max_coverage: bool = False,
) -> List[Tuple[float, float, float]]:
    """
    Pick one or more continuous ≤10 min windows ranked by intensity/controversy.

    Each clip is a single uninterrupted dialogue cut (no stitching). Windows that
    score well enough relative to the best window are kept (non-overlapping).
    Returns list of (start, end, score) sorted by score descending.

    If max_coverage=True, pack as many full-length non-overlapping windows as
    fit in the sermon (for maximum shorts/TikTok inventory).
    """
    if not lines:
        end = min(window_sec, audio_duration) if audio_duration > 0 else window_sec
        return [(0.0, max(end, 30.0), 0.0)]

    total_end = max(lines[-1].end, audio_duration or 0.0)
    if total_end <= 0:
        return [(0.0, min(window_sec, 60.0), 0.0)]

    win = min(window_sec, total_end)
    if total_end <= window_sec + 1.0:
        dens, _, _ = _score_window(lines, 0.0, total_end)
        return [(0.0, total_end, dens)]

    # Score all candidate windows
    # Finer step when packing max coverage for denser placement choices
    step = 10.0 if max_coverage else step_sec
    candidates: List[Tuple[float, float, float]] = []  # start, end, score
    t = 0.0
    min_lines = 4 if max_coverage else 8
    while t + win <= total_end + 0.05:
        w_end = t + win
        dens, count, _peak = _score_window(lines, t, w_end)
        if count >= min_lines:
            candidates.append((t, w_end, dens))
        t += step

    if not candidates:
        dens, _, _ = _score_window(lines, 0.0, win)
        return [(0.0, win, dens)]

    candidates.sort(key=lambda x: x[2], reverse=True)
    best_score = candidates[0][2]

    if max_coverage:
        # Pack every full window that fits; abutting OK (no artificial gap)
        floor = 0.0
        gap = 0.0
        capacity = max(1, int(total_end // window_sec))
        limit = max(capacity, min(max_clips, capacity + 2))
    else:
        floor = max(0.15, best_score * min_relative_score)
        gap = min_gap_sec
        capacity = max(1, int(total_end // window_sec))
        limit = min(max_clips, capacity + 1)

    selected: List[Tuple[float, float, float]] = []
    for start, end, sc in candidates:
        if sc < floor:
            if max_coverage:
                continue  # still consider lower later? sorted desc so break
            break
        # Reject if overlaps an already chosen window (with gap)
        ok = True
        for s2, e2, _ in selected:
            if not (end + gap <= s2 or start >= e2 + gap):
                ok = False
                break
        if not ok:
            continue
        start, end = _snap_window(lines, start, end, total_end, window_sec)
        # re-check overlap after snap
        ok = True
        for s2, e2, _ in selected:
            if not (end + gap <= s2 or start >= e2 + gap):
                ok = False
                break
        if not ok:
            continue
        selected.append((start, end, sc))
        if len(selected) >= limit:
            break

    # Max-coverage: tile abutting full-length windows across the whole sermon
    # so inventory = floor(duration / window). Number clips by intensity rank.
    if max_coverage:
        tiled: List[Tuple[float, float, float]] = []
        cursor = 0.0
        while cursor + win <= total_end + 0.05:
            dens, count, _ = _score_window(lines, cursor, cursor + win)
            # Keep every full slot; near-silent still included for full coverage
            if count < 1:
                dens = 0.0
            s, e = cursor, cursor + win
            # Prefer snapping open to a nearby lyric when it stays in-slot
            s2, e2 = _snap_window(lines, s, e, total_end, window_sec)
            if e2 - s2 >= win * 0.98 and s2 >= cursor - 1.0 and e2 <= cursor + win + 1.0:
                # Keep exact tile bounds for non-overlap packing
                dens2, _, _ = _score_window(lines, s, e)
                dens = dens2
            tiled.append((s, e, dens))
            cursor += win
        selected = tiled if tiled else selected

    if not selected:
        s, e, sc = candidates[0]
        s, e = _snap_window(lines, s, e, total_end, window_sec)
        selected = [(s, e, sc)]

    # Rank by score (best first) for clip numbering
    selected.sort(key=lambda x: x[2], reverse=True)
    return selected


def select_tiktok_segments(
    lines: List[LyricLine],
    max_total: float = 600.0,
    audio_duration: float = 0.0,
    **_kwargs: object,
) -> List[Tuple[float, float]]:
    """Back-compat: returns (start, end) pairs for each selected continuous window."""
    wins = select_tiktok_windows(
        lines, audio_duration=audio_duration, window_sec=max_total
    )
    return [(s, e) for s, e, _sc in wins]


def render_tiktok_window(
    audio: Path,
    lines: List[LyricLine],
    start: float,
    end: float,
    out_path: Path,
    font_path: Path,
    title: str,
    work: Path,
    width: int = 1080,
    height: int = 1920,
    score: float = 0.0,
    clip_index: int = 1,
    max_duration: Optional[float] = None,
) -> None:
    """Render one continuous highlight window (no multi-segment stitch)."""
    s, e = start, end
    if max_duration is not None and e - s > max_duration:
        e = s + max_duration
    if e <= s:
        raise ValueError(f"Invalid window {s}-{e}")
    total = e - s

    shifted: List[LyricLine] = []
    for ln in lines:
        if ln.end <= s or ln.start >= e:
            continue
        a = max(ln.start, s)
        b = min(ln.end, e)
        if b - a < 0.12:
            continue
        shifted.append(
            LyricLine(
                start=a - s,
                end=b - s,
                text=ln.text,
                topic=ln.topic,
                score=ln.score,
            )
        )

    frames_dir = work / f"tiktok_frames_{clip_index:02d}"
    if frames_dir.exists():
        shutil.rmtree(frames_dir)
    clips = build_timeline_images(
        lines=shifted,
        duration=total,
        width=width,
        height=height,
        font_path=font_path,
        title=title,
        out_dir=frames_dir,
        max_type_steps=3,
    )
    concat_list = work / f"tiktok_{clip_index:02d}.ffconcat"
    write_concat_list(clips, concat_list)

    audio_out = work / f"tiktok_audio_{clip_index:02d}.m4a"
    proc = subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{s:.3f}",
            "-i", str(audio),
            "-t", f"{total:.3f}",
            "-vn",
            "-map", "0:a:0",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            str(audio_out),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        proc = subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(audio),
                "-af", f"atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS",
                "-vn",
                "-c:a", "aac",
                "-b:a", "192k",
                str(audio_out),
            ],
            capture_output=True,
            text=True,
        )
    if proc.returncode != 0:
        raise RuntimeError(f"tiktok audio extract failed: {proc.stderr[-1500:]}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    encode_concat(concat_list, audio_out, out_path, total, bitrate="6M")
    meta = {
        "title": title,
        "clip_index": clip_index,
        "total_sec": total,
        "window": {"start": s, "end": e, "duration": total, "score": score},
        "style": "stomp-kinetic-wordcloud-continuous",
        "mode": "continuous_high_intensity_window",
    }
    Path(str(out_path)[:-4] + ".json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


def media_dir(audio: Path, kind: str) -> Path:
    """Subdirectory for a media kind: landscape | portrait | tiktok | shorts."""
    return audio.parent / kind


def clip_manifest_path(audio: Path, stem: str, kind: str) -> Path:
    return media_dir(audio, kind) / f"{stem}.manifest.json"


def multi_clips_complete(
    audio: Path,
    stem: str,
    kind: str,
    min_dur: float = 25.0,
    max_dur: float = 620.0,
    min_bytes: int = 1_500_000,
) -> bool:
    """True if multi-clip set exists and all listed files are large/long enough."""
    manifest = clip_manifest_path(audio, stem, kind)
    if not manifest.exists():
        return False
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception:
        return False
    clips = data.get("clips") or []
    if not clips:
        return False
    cdir = media_dir(audio, kind)
    for c in clips:
        name = c.get("file") or c.get("path")
        if not name:
            return False
        p = Path(name)
        if not p.is_absolute():
            p = cdir / Path(name).name
        if not p.exists() or p.stat().st_size < min_bytes:
            return False
        vd = probe_duration(p)
        if vd < min_dur or vd > max_dur:
            return False
        # Hard rule for shorts: never accept exactly 3:00 or longer
        if kind == "shorts" and vd >= 180.0:
            return False
    return True


def tiktok_clips_complete(audio: Path, stem: str) -> bool:
    return multi_clips_complete(audio, stem, "tiktok", min_dur=25.0, max_dur=620.0, min_bytes=3_000_000)


def shorts_clips_complete(audio: Path, stem: str) -> bool:
    # max_dur exclusive of 180: must be strictly under 3 minutes
    return multi_clips_complete(
        audio, stem, "shorts",
        min_dur=20.0,
        max_dur=SHORTS_MAX_SEC + 0.05,  # allow tiny float noise under 179.05
        min_bytes=1_200_000,
    )


def landscape_path(audio: Path, stem: str) -> Path:
    return media_dir(audio, "landscape") / f"{stem}.mp4"


def portrait_path(audio: Path, stem: str) -> Path:
    return media_dir(audio, "portrait") / f"{stem}.mp4"


def clip_output_name(stem: str, index: int) -> str:
    """YouTube-friendly clip filename: '<stem> Part N.mp4' (no zero-pad)."""
    return f"{stem} Part {index}.mp4"


def clear_prior_clips(cdir: Path, stem: str) -> None:
    """Remove prior clip mp4/json/partials for this stem (old .clipNN and Part N)."""
    patterns = (
        f"{stem}.clip*.mp4",
        f"{stem}.clip*.json",
        f"{stem}.clip*.mp4.partial.mp4",
        f"{stem} Part *.mp4",
        f"{stem} Part *.json",
        f"{stem} Part *.mp4.partial.mp4",
    )
    for pat in patterns:
        for old in cdir.glob(pat):
            old.unlink(missing_ok=True)  # type: ignore[arg-type]


def render_multi_clips(
    audio: Path,
    lines: List[LyricLine],
    windows: List[Tuple[float, float, float]],
    stem: str,
    title: str,
    font: Path,
    work: Path,
    kind: str,
    width: int,
    height: int,
    max_duration: Optional[float] = None,
) -> List[dict]:
    """Render multiple continuous windows into media_dir/kind as '<stem> Part N.mp4'."""
    cdir = media_dir(audio, kind)
    cdir.mkdir(parents=True, exist_ok=True)
    clear_prior_clips(cdir, stem)

    clip_meta: List[dict] = []
    for i, (s0, e0, sc0) in enumerate(windows, start=1):
        if max_duration is not None and e0 - s0 > max_duration:
            e0 = s0 + max_duration
        clip_name = clip_output_name(stem, i)
        out_path = cdir / clip_name
        render_tiktok_window(
            audio=audio,
            lines=lines,
            start=s0,
            end=e0,
            out_path=out_path,
            font_path=font,
            title=title,
            work=work,
            width=width,
            height=height,
            score=sc0,
            clip_index=i,
            max_duration=max_duration,
        )
        clip_meta.append(
            {
                "file": clip_name,
                "index": i,
                "start": s0,
                "end": e0,
                "duration": e0 - s0,
                "score": sc0,
            }
        )
        log(
            f"OK {kind:9s} {stem} Part {i} "
            f"window={s0:.1f}-{e0:.1f}s ({e0 - s0:.0f}s continuous score={sc0:.2f})"
        )

    manifest = {
        "stem": stem,
        "title": title,
        "kind": kind,
        "style": "stomp-kinetic-wordcloud-multi-window",
        "clips": clip_meta,
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    clip_manifest_path(audio, stem, kind).write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    log(f"OK {kind:9s} set {stem} clips={len(clip_meta)} -> {kind}/")
    return clip_meta


def extract_title(stem: str) -> str:
    parts = [p.strip() for p in stem.split(",")]
    if len(parts) >= 3:
        return ", ".join(parts[1:-1]).strip() or stem
    if len(parts) == 2:
        return parts[0]
    return stem


def probe_duration(audio: Path) -> float:
    r = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1",
            str(audio),
        ],
        capture_output=True,
        text=True,
    )
    try:
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def output_is_complete(path: Path, variant: str, audio_duration: float) -> bool:
    """True if output exists, large enough, and long enough for the variant."""
    if not path.exists() or path.stat().st_size <= 50_000:
        return False
    if audio_duration <= 0:
        return True
    vd = probe_duration(path)
    if vd <= 0:
        return False
    if variant == "tiktok":
        return vd >= min(30.0, audio_duration * 0.5) and vd <= 600.0
    if variant == "shorts":
        # Strictly under 3:00
        return vd >= min(20.0, audio_duration * 0.5) and vd < 180.0
    # Full sermon videos should cover most of the audio
    return vd >= audio_duration * 0.90


def process_one(
    audio: Path,
    variants: Sequence[str],
    force: bool = False,
    preview_seconds: float = 0.0,
    max_coverage: bool = False,
) -> JobResult:
    t0 = time.time()
    stem = audio.stem
    lyrics = audio.parent / f"{stem}.lyrics.txt"
    if not lyrics.exists():
        return JobResult(stem=stem, status="error", error="missing lyrics")

    outs = {
        "landscape": landscape_path(audio, stem),
        "portrait": portrait_path(audio, stem),
    }
    audio_duration = probe_duration(audio)
    # Full completion: L + P + tiktok multi + shorts multi
    stomp_marker = audio.parent / f"{stem}.stomp.v5.ok"

    def variant_done(v: str) -> bool:
        if v == "tiktok":
            return tiktok_clips_complete(audio, stem)
        if v == "shorts":
            return shorts_clips_complete(audio, stem)
        return output_is_complete(outs[v], v, audio_duration)

    needed = [v for v in variants if force or not variant_done(v)]
    if not needed:
        produced = []
        for v in variants:
            if v == "tiktok" and tiktok_clips_complete(audio, stem):
                produced.append(str(clip_manifest_path(audio, stem, "tiktok")))
            elif v == "shorts" and shorts_clips_complete(audio, stem):
                produced.append(str(clip_manifest_path(audio, stem, "shorts")))
            elif v in outs and outs[v].exists():
                produced.append(str(outs[v]))
        return JobResult(
            stem=stem,
            status="skipped",
            outputs=produced,
            seconds=time.time() - t0,
        )

    try:
        font = find_font()
        lines = parse_lyrics(lyrics)
        if not lines:
            return JobResult(stem=stem, status="error", error="no lyric lines")
        title = extract_title(stem)
        duration = audio_duration or (lines[-1].end + 1.0)

        if preview_seconds and preview_seconds > 0:
            duration = min(duration, preview_seconds)
            lines = [ln for ln in lines if ln.start < duration]
            for ln in lines:
                if ln.end > duration:
                    ln.end = duration

        with tempfile.TemporaryDirectory(prefix="kinetic_") as td:
            work = Path(td)

            if "landscape" in needed:
                outs["landscape"].parent.mkdir(parents=True, exist_ok=True)
                render_full_variant(
                    audio=audio, lines=lines, duration=duration,
                    out_path=outs["landscape"],
                    width=1920, height=1080,
                    font_path=font, title=title, work=work,
                )
                log(f"OK landscape  {stem}")

            if "portrait" in needed:
                outs["portrait"].parent.mkdir(parents=True, exist_ok=True)
                render_full_variant(
                    audio=audio, lines=lines, duration=duration,
                    out_path=outs["portrait"],
                    width=1080, height=1920,
                    font_path=font, title=title, work=work,
                )
                log(f"OK portrait   {stem}")

            if "tiktok" in needed:
                # Standard continuous high-intensity windows (same as Fisher / viral samples)
                windows = select_tiktok_windows(
                    lines,
                    audio_duration=duration,
                    window_sec=TIKTOK_MAX_SEC,
                    max_coverage=max_coverage,
                )
                if preview_seconds and preview_seconds > 0:
                    s0, e0, sc0 = windows[0]
                    windows = [(s0, min(e0, s0 + preview_seconds), sc0)]
                render_multi_clips(
                    audio, lines, windows, stem, title, font, work,
                    kind="tiktok", width=1080, height=1920,
                    max_duration=TIKTOK_MAX_SEC,
                )

            if "shorts" in needed:
                # Strictly <3 min portrait viral windows (target 179s) — Fisher defaults
                windows = select_tiktok_windows(
                    lines,
                    audio_duration=duration,
                    window_sec=SHORTS_MAX_SEC,
                    step_sec=10.0,
                    min_relative_score=0.48,
                    max_clips=24,
                    min_gap_sec=20.0,
                    max_coverage=max_coverage,
                )
                # Hard-clamp each window end so duration never reaches 180s
                clamped: List[Tuple[float, float, float]] = []
                for s0, e0, sc0 in windows:
                    e0 = min(e0, s0 + SHORTS_MAX_SEC)
                    if e0 - s0 > SHORTS_MAX_SEC:
                        e0 = s0 + SHORTS_MAX_SEC
                    if e0 > s0 + 0.5:
                        clamped.append((s0, e0, sc0))
                windows = clamped
                if preview_seconds and preview_seconds > 0:
                    s0, e0, sc0 = windows[0]
                    windows = [(s0, min(e0, s0 + min(preview_seconds, SHORTS_MAX_SEC)), sc0)]
                render_multi_clips(
                    audio, lines, windows, stem, title, font, work,
                    kind="shorts", width=1080, height=1920,
                    max_duration=SHORTS_MAX_SEC,
                )

        produced: List[str] = []
        if "landscape" in needed and outs["landscape"].exists():
            produced.append(str(outs["landscape"]))
        if "portrait" in needed and outs["portrait"].exists():
            produced.append(str(outs["portrait"]))
        if "tiktok" in needed and tiktok_clips_complete(audio, stem):
            produced.append(str(clip_manifest_path(audio, stem, "tiktok")))
        if "shorts" in needed and shorts_clips_complete(audio, stem):
            produced.append(str(clip_manifest_path(audio, stem, "shorts")))

        lp_ok = all(output_is_complete(outs[v], v, duration) for v in ("landscape", "portrait"))
        tt_ok = tiktok_clips_complete(audio, stem)
        sh_ok = shorts_clips_complete(audio, stem)
        if lp_ok and tt_ok and sh_ok:
            stomp_marker.write_text(
                json.dumps(
                    {
                        "style": "stomp-kinetic-v5-wordcloud-shorts",
                        "stem": stem,
                        "ts": datetime.now(timezone.utc).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
        return JobResult(stem=stem, status="ok", outputs=produced, seconds=time.time() - t0)
    except Exception as e:
        tb = traceback.format_exc()
        log(f"FAIL {stem}: {e}")
        FAILED_PATH.parent.mkdir(parents=True, exist_ok=True)
        with FAILED_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"stem": stem, "error": str(e), "trace": tb, "ts": datetime.now(timezone.utc).isoformat()}) + "\n")
        return JobResult(stem=stem, status="error", error=str(e), seconds=time.time() - t0)


def discover_jobs(directory: Path) -> List[Path]:
    files = sorted(
        list(directory.glob("*.mp3")) + list(directory.glob("*.MP3")),
        key=lambda p: p.name.lower(),
    )
    return [a for a in files if (a.parent / f"{a.stem}.lyrics.txt").exists() and (a.parent / f"{a.stem}.lyrics.txt").stat().st_size > 50]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", type=Path, default=Path("."), help="Sermon folder with mp3+lyrics")
    ap.add_argument(
        "--variants",
        nargs="+",
        choices=["landscape", "portrait", "tiktok", "shorts"],
        default=["landscape", "portrait", "tiktok", "shorts"],
    )
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--only", type=str, default="")
    ap.add_argument("--preview-seconds", type=float, default=0.0, help="Only render first N seconds (quick review)")
    ap.add_argument(
        "--redo-existing",
        action="store_true",
        help="Only process sermons that already have at least one .mp4 output",
    )
    ap.add_argument(
        "--bg-color",
        type=str,
        default="0,0,0",
        help="Background RGB as R,G,B or #RRGGBB (text colors auto-complement for max contrast)",
    )
    ap.add_argument(
        "--font-path",
        type=str,
        default="",
        help="Optional TTF/OTF path (e.g. site brand font)",
    )
    ap.add_argument(
        "--topic-colors-json",
        type=str,
        default="",
        help='Optional JSON object mapping topic-> [R,G,B], e.g. {"default":[255,255,255]}',
    )
    ap.add_argument(
        "--max-coverage-clips",
        action="store_true",
        help="Pack as many non-overlapping shorts/TikTok windows as the sermon allows",
    )
    args = ap.parse_args()

    if os.environ.get("KINETIC_INSPIRE_BOOST", "").strip() in ("1", "true", "yes"):
        enable_inspire_intensity_boost()
        log("inspire intensity boost ON")

    try:
        bg = parse_rgb(args.bg_color)
    except ValueError as e:
        print(f"Invalid --bg-color: {e}", file=sys.stderr)
        return 2
    topic_override = None
    if args.topic_colors_json:
        try:
            raw = json.loads(args.topic_colors_json)
            topic_override = {
                str(k): (int(v[0]), int(v[1]), int(v[2])) for k, v in raw.items()
            }
        except Exception as e:
            print(f"Invalid --topic-colors-json: {e}", file=sys.stderr)
            return 2
    set_render_palette(bg, topic_colors=topic_override)
    if args.font_path:
        fp = Path(args.font_path).expanduser()
        if not fp.exists():
            print(f"Font not found: {fp}", file=sys.stderr)
            return 2
        set_font_override(fp)
        log(f"font override={fp}")
    log(f"palette bg={bg} primary_text={ACTIVE_TOPIC_COLORS['default']}")

    jobs = discover_jobs(args.dir)
    if args.only:
        jobs = [j for j in jobs if args.only.lower() in j.name.lower()]
    if args.redo_existing:
        def has_video(a: Path) -> bool:
            s = a.stem
            root = a.parent
            if landscape_path(a, s).exists() or portrait_path(a, s).exists():
                return True
            if (root / f"{s}.mp4").exists() or (root / f"{s}.portrait.mp4").exists():
                return True
            for kind in ("tiktok", "shorts"):
                d = root / kind
                if d.exists() and any(d.glob(f"{s}.clip*.mp4")):
                    return True
            return False
        jobs = [j for j in jobs if has_video(j)]
    if args.offset:
        jobs = jobs[args.offset :]
    if args.limit:
        jobs = jobs[: args.limit]

    log(f"STOMP kinetic typography: {len(jobs)} jobs in {args.dir}")
    log(
        f"Variants: {args.variants} workers={args.workers} force={args.force} "
        f"preview={args.preview_seconds} max_coverage={args.max_coverage_clips}"
    )

    progress = load_progress()
    if not progress.get("started_at"):
        progress["started_at"] = datetime.now(timezone.utc).isoformat()
    progress["style"] = "stomp-kinetic-v2"

    ok = skip = err = 0

    def handle(res: JobResult, audio: Path) -> None:
        nonlocal ok, skip, err
        if res.status == "ok":
            ok += 1
        elif res.status == "skipped":
            skip += 1
        else:
            err += 1
        progress["completed"][audio.stem] = {
            "status": res.status,
            "seconds": res.seconds,
            "outputs": res.outputs,
            "error": res.error,
        }

    if args.workers <= 1:
        for i, audio in enumerate(jobs, 1):
            log(f"[{i}/{len(jobs)}] {audio.name}")
            res = process_one(
                audio,
                args.variants,
                force=args.force,
                preview_seconds=args.preview_seconds,
                max_coverage=args.max_coverage_clips,
            )
            handle(res, audio)
            if i % 2 == 0:
                save_progress(progress)
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {
                ex.submit(
                    process_one,
                    audio,
                    args.variants,
                    args.force,
                    args.preview_seconds,
                    args.max_coverage_clips,
                ): audio
                for audio in jobs
            }
            done = 0
            for fut in as_completed(futs):
                done += 1
                audio = futs[fut]
                res = fut.result()
                handle(res, audio)
                log(f"[{done}/{len(jobs)}] {res.status} {audio.name} ({res.seconds:.1f}s)")
                if done % 2 == 0:
                    save_progress(progress)

    save_progress(progress)
    log(f"DONE ok={ok} skipped={skip} errors={err} total={len(jobs)}")
    print(f"\nSummary: ok={ok} skipped={skip} errors={err} total={len(jobs)}")
    return 1 if err else 0


if __name__ == "__main__":
    sys.exit(main())
