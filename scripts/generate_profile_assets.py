#!/usr/bin/env python3


from __future__ import annotations

import colorsys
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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from PIL import Image

USER_AGENT = "github-profile-assets-generator/1.0"
DEFAULT_OUTPUT_DIR = Path("dist")

FALLBACK_LANG_COLORS = {
    "Python": "#3572A5",
    "C++": "#f34b7d",
    "C": "#555555",
    "C#": "#178600",
    "JavaScript": "#f1e05a",
    "TypeScript": "#3178c6",
    "Shell": "#89e051",
    "HTML": "#e34c26",
    "CSS": "#563d7c",
    "Go": "#00ADD8",
    "Rust": "#dea584",
    "Java": "#b07219",
    "Kotlin": "#A97BFF",
    "CMake": "#DA3434",
    "Makefile": "#427819",
}


def http_get_bytes(url: str, token: str | None = None) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def http_get_json(url: str, token: str | None = None) -> Any:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_graphql(query: str, variables: dict[str, Any], token: str) -> dict[str, Any]:
    payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "User-Agent": USER_AGENT,
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "errors" in data:
        raise RuntimeError(f"GraphQL errors: {data['errors']}")
    return data["data"]


def rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def mix_hex(c1: str, c2: str, t: float) -> str:
    r1, g1, b1 = hex_to_rgb(c1)
    r2, g2, b2 = hex_to_rgb(c2)
    r = round(r1 + (r2 - r1) * t)
    g = round(g1 + (g2 - g1) * t)
    b = round(b1 + (b2 - b1) * t)
    return rgb_to_hex(r, g, b)


def rgb_distance(c1: tuple[float, float, float], c2: tuple[float, float, float]) -> float:
    dr = (c1[0] - c2[0]) / 255.0
    dg = (c1[1] - c2[1]) / 255.0
    db = (c1[2] - c2[2]) / 255.0
    return math.sqrt(0.30 * dr * dr + 0.59 * dg * dg + 0.11 * db * db)


def clamp_for_theme(rgb: tuple[float, float, float], is_dark: bool, preserve_neutral: bool = False) -> str:
    r, g, b = rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0
    h, l, s = colorsys.rgb_to_hls(r, g, b)

    if is_dark:
        l = max(0.56, min(0.92, l))
        if not preserve_neutral:
            s = max(0.30, min(0.88, s))
    else:
        l = max(0.34, min(0.62, l))
        if not preserve_neutral:
            s = max(0.35, min(0.85, s))
        else:
            # Softly tint pure white on light background so it stays visible
            l = min(0.58, l)
            s = min(0.30, s)

    nr, ng, nb = colorsys.hls_to_rgb(h, l, s)
    return rgb_to_hex(round(nr * 255), round(ng * 255), round(nb * 255))


def extract_palette_from_avatar(avatar_bytes: bytes) -> dict[str, Any]:
    img = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
    img = img.resize((96, 96), Image.Resampling.LANCZOS)

    bg = Image.new("RGBA", img.size, (128, 128, 128, 255))
    opaque_img = Image.alpha_composite(bg, img).convert("RGB")

    alpha = img.split()[3]
    alpha_data = alpha.get_flattened_data() if hasattr(alpha, "get_flattened_data") else alpha.getdata()

    quantized = opaque_img.quantize(colors=8, method=Image.Quantize.MEDIANCUT)
    palette_raw = quantized.getpalette() or []
    q_data = quantized.get_flattened_data() if hasattr(quantized, "get_flattened_data") else quantized.getdata()

    counts: dict[int, int] = defaultdict(int)
    for idx, a in zip(q_data, alpha_data):
        if a >= 128:
            counts[idx] += 1

    total_pixels = max(1, sum(counts.values()))
    clusters: list[dict[str, Any]] = []
    for idx, count in counts.items():
        base = idx * 3
        if base + 2 >= len(palette_raw):
            continue
        rgb = (float(palette_raw[base]), float(palette_raw[base + 1]), float(palette_raw[base + 2]))
        h, l, s = colorsys.rgb_to_hls(*(c / 255.0 for c in rgb))
        share = count / total_pixels
        if share < 0.015:
            continue
        clusters.append({
            "rgb": rgb,
            "h": h,
            "l": l,
            "s": s,
            "share": share,
        })

    if not clusters:
        primary_rgb = (59.0, 130.0, 246.0)
        secondary_rgb = (191.0, 219.0, 254.0)
    else:
        # Primary: favor prominent, genuinely chromatic midtones (avoid flat white/black)
        def primary_score(c: dict[str, Any]) -> float:
            chroma_bonus = 0.25 + (c["s"] ** 0.9) * 1.4
            midtone_weight = 1.0 - abs(c["l"] - 0.50) * 0.85
            return c["share"] * chroma_bonus * max(0.25, midtone_weight)

        clusters.sort(key=primary_score, reverse=True)
        primary = clusters[0]
        primary_rgb = primary["rgb"]

        best_secondary = None
        best_score = -1.0
        for c in clusters[1:]:
            if c["share"] < 0.03:
                continue
            dist = rgb_distance(primary_rgb, c["rgb"])
            if dist < 0.16:
                continue
            contrast_score = (dist ** 1.2) * (c["share"] ** 0.45) * (0.75 + 0.5 * c["s"])
            if contrast_score > best_score:
                best_score = contrast_score
                best_secondary = c

        if best_secondary is not None:
            secondary_rgb = best_secondary["rgb"]
            secondary_is_neutral = best_secondary["s"] < 0.22
        else:
            ph, pl, ps = colorsys.rgb_to_hls(*(c / 255.0 for c in primary_rgb))
            nr, ng, nb = colorsys.hls_to_rgb(ph, min(0.88, pl + 0.20), max(0.20, ps * 0.75))
            secondary_rgb = (nr * 255.0, ng * 255.0, nb * 255.0)
            secondary_is_neutral = ps < 0.22

        primary_is_neutral = primary["s"] < 0.22

    if not clusters:
        primary_is_neutral = False
        secondary_is_neutral = True

    primary_dark = clamp_for_theme(primary_rgb, is_dark=True, preserve_neutral=primary_is_neutral)
    secondary_dark = clamp_for_theme(secondary_rgb, is_dark=True, preserve_neutral=secondary_is_neutral)

    primary_light = clamp_for_theme(primary_rgb, is_dark=False, preserve_neutral=primary_is_neutral)
    secondary_light = clamp_for_theme(secondary_rgb, is_dark=False, preserve_neutral=secondary_is_neutral)

    dark_bg = "#161b22"
    light_bg = "#ebedf0"

    dots_dark = [
        dark_bg,
        mix_hex(dark_bg, primary_dark, 0.36),
        mix_hex(dark_bg, primary_dark, 0.58),
        mix_hex(dark_bg, primary_dark, 0.80),
        primary_dark,
    ]
    dots_light = [
        light_bg,
        mix_hex(light_bg, primary_light, 0.30),
        mix_hex(light_bg, primary_light, 0.54),
        mix_hex(light_bg, primary_light, 0.78),
        primary_light,
    ]

    return {
        "primary_dark": primary_dark,
        "secondary_dark": secondary_dark,
        "primary_light": primary_light,
        "secondary_light": secondary_light,
        "dots_dark_list": dots_dark,
        "dots_light_list": dots_light,
    }


GRAPHQL_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    avatarUrl
    name
    contributionsCollection(from: $from, to: $to) {
      totalCommitContributions
      restrictedContributionsCount
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            date
            contributionCount
            contributionLevel
          }
        }
      }
      commitContributionsByRepository(maxRepositories: 50) {
        contributions {
          totalCount
        }
        repository {
          name
          isPrivate
          languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
            edges {
              size
              node {
                name
                color
              }
            }
          }
        }
      }
    }
  }
}
"""


def fetch_stats_graphql(username: str, token: str) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=364)
    data = http_graphql(
        GRAPHQL_QUERY,
        {
            "login": username,
            "from": since.strftime("%Y-%m-%dT00:00:00Z"),
            "to": now.strftime("%Y-%m-%dT23:59:59Z"),
        },
        token,
    )
    user = data["user"]
    col = user["contributionsCollection"]

    total_commits = col["totalCommitContributions"] + col["restrictedContributionsCount"]
    total_contributions = col["contributionCalendar"]["totalContributions"]

    level_map = {
        "NONE": 0,
        "FIRST_QUARTILE": 1,
        "SECOND_QUARTILE": 2,
        "THIRD_QUARTILE": 3,
        "FOURTH_QUARTILE": 4,
    }
    weeks = col["contributionCalendar"]["weeks"]
    num_cols = len(weeks)
    calendar_grid = [[0] * num_cols for _ in range(7)]
    monthly_map: dict[str, int] = defaultdict(int)
    for c_idx, week in enumerate(weeks):
        for day in week["contributionDays"]:
            ym = day["date"][:7]  # YYYY-MM
            monthly_map[ym] += day["contributionCount"]
            dt = datetime.strptime(day["date"], "%Y-%m-%d")
            r_idx = (dt.weekday() + 1) % 7
            calendar_grid[r_idx][c_idx] = level_map.get(day.get("contributionLevel", "NONE"), 0)

    months = _build_last_12_months(now, monthly_map)

    lang_scores: dict[str, float] = defaultdict(float)
    lang_colors: dict[str, str] = {}
    for entry in col["commitContributionsByRepository"]:
        commits = entry["contributions"]["totalCount"]
        if commits <= 0:
            continue
        edges = entry["repository"]["languages"]["edges"]
        if not edges:
            continue
        total_size = sum(e["size"] for e in edges)
        if total_size <= 0:
            continue
        for e in edges:
            name = e["node"]["name"]
            color = e["node"].get("color") or FALLBACK_LANG_COLORS.get(name, "#8b949e")
            lang_scores[name] += commits * (e["size"] / total_size)
            lang_colors.setdefault(name, color)

    languages = _finalize_languages(lang_scores, lang_colors)
    return {
        "source": "graphql",
        "avatar_url": user["avatarUrl"],
        "display_name": user.get("name") or username,
        "total_commits": total_commits,
        "total_contributions": total_contributions,
        "metric_label": "contributions",
        "languages": languages,
        "months": months,
        "calendar_grid": calendar_grid,
    }


def fetch_calendar_html_fallback(username: str) -> list[list[int]]:
    try:
        raw = http_get_bytes(f"https://github.com/users/{username}/contributions").decode("utf-8", errors="ignore")
        pairs = re.findall(r'data-date="(\d{4}-\d{2}-\d{2})"[^>]*?data-level="([0-4])"', raw)
        if not pairs:
            pairs = [(d, l) for l, d in re.findall(r'data-level="([0-4])"[^>]*?data-date="(\d{4}-\d{2}-\d{2})"', raw)]
        if pairs:
            by_date = {d: int(l) for d, l in pairs}
            dates = sorted(by_date.keys())
            start = datetime.strptime(dates[0], "%Y-%m-%d")
            end = datetime.strptime(dates[-1], "%Y-%m-%d")
            start -= timedelta(days=(start.weekday() + 1) % 7)
            num_cols = ((end - start).days // 7) + 1
            grid = [[0] * num_cols for _ in range(7)]
            cur = start
            while cur <= end:
                d_str = cur.strftime("%Y-%m-%d")
                delta = (cur - start).days
                col = delta // 7
                row = delta % 7
                if d_str in by_date:
                    grid[row][col] = by_date[d_str]
                cur += timedelta(days=1)
            return grid
    except Exception:
        pass

    grid = [[0] * 53 for _ in range(7)]
    glider = [(0, 1), (1, 2), (2, 0), (2, 1), (2, 2)]
    for dr, dc in glider:
        grid[(1 + dr) % 7][(6 + dc) % 53] = 3
        grid[(2 + dr) % 7][(26 + dc) % 53] = 2
    return grid


def fetch_stats_rest_fallback(username: str) -> dict[str, Any]:
    profile = http_get_json(f"https://api.github.com/users/{username}")
    repos = http_get_json(f"https://api.github.com/users/{username}/repos?per_page=100&sort=pushed")

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=365)

    active_repos = []
    for r in repos:
        if r.get("fork"):
            continue
        pushed_str = r.get("pushed_at")
        if pushed_str:
            pushed = datetime.fromisoformat(pushed_str.replace("Z", "+00:00"))
            if pushed >= cutoff:
                active_repos.append(r)

    if not active_repos:
        active_repos = [r for r in repos if not r.get("fork")]

    lang_bytes: dict[str, float] = defaultdict(float)
    lang_colors: dict[str, str] = {}
    monthly_map: dict[str, int] = defaultdict(int)

    for r in active_repos:
        pushed_str = r.get("pushed_at")
        if pushed_str:
            monthly_map[pushed_str[:7]] += 1
        langs_url = r.get("languages_url")
        if not langs_url:
            continue
        try:
            repo_langs = http_get_json(langs_url)
            for name, size in repo_langs.items():
                lang_bytes[name] += size
                lang_colors.setdefault(name, FALLBACK_LANG_COLORS.get(name, "#8b949e"))
        except urllib.error.HTTPError:
            if r.get("language"):
                name = r["language"]
                lang_bytes[name] += max(1, r.get("size", 1))
                lang_colors.setdefault(name, FALLBACK_LANG_COLORS.get(name, "#8b949e"))

    months = _build_last_12_months(now, monthly_map)
    languages = _finalize_languages(lang_bytes, lang_colors)
    return {
        "source": "rest-fallback",
        "avatar_url": profile["avatar_url"],
        "display_name": profile.get("name") or username,
        "total_commits": len(active_repos),
        "total_contributions": len(active_repos),
        "metric_label": "active repos",
        "languages": languages,
        "months": months,
        "calendar_grid": fetch_calendar_html_fallback(username),
    }


def _build_last_12_months(now: datetime, monthly_map: dict[str, int]) -> list[dict[str, Any]]:
    month_names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    months = []
    year = now.year
    month = now.month
    for _ in range(12):
        key = f"{year:04d}-{month:02d}"
        months.append({
            "key": key,
            "label": month_names[month - 1],
            "count": monthly_map.get(key, 0),
        })
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    months.reverse()
    return months


def _finalize_languages(scores: dict[str, float], colors: dict[str, str], limit: int = 6) -> list[dict[str, Any]]:
    total = sum(scores.values())
    if total <= 0:
        return []
    ordered = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    result = []
    for name, val in ordered[:limit]:
        result.append({
            "name": name,
            "value": val,
            "pct": (val / total) * 100.0,
            "color": colors.get(name, "#8b949e"),
        })
    if len(ordered) > limit:
        rest = sum(v for _, v in ordered[limit:])
        if rest / total >= 0.01:
            result.append({
                "name": "Other",
                "value": rest,
                "pct": (rest / total) * 100.0,
                "color": "#8b949e",
            })
    return result


FONT_STACK = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO_STACK = "ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, monospace"


def render_banner_svg(
    username: str,
    primary: str,
    secondary: str,
    mode: str,
) -> str:
    safe_user = html.escape(username)
    grad_id = f"textGrad-{mode}"

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="860" height="76" viewBox="0 0 860 76" role="img" aria-label="{safe_user}">
  <defs>
    <linearGradient id="{grad_id}" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{primary}" />
      <stop offset="100%" stop-color="{secondary}" />
    </linearGradient>
  </defs>

  <text x="430" y="54" text-anchor="middle" fill="url(#{grad_id})" font-family="{FONT_STACK}" font-size="52" font-weight="800" letter-spacing="2">{safe_user}</text>
</svg>
"""


def render_stats_svg(
    stats: dict[str, Any],
    primary: str,
    secondary: str,
    mode: str,
) -> str:
    is_dark = mode == "dark"
    bg = "#0d1117" if is_dark else "#ffffff"
    text_main = "#e6edf3" if is_dark else "#1f2328"
    text_muted = "#8b949e" if is_dark else "#656d76"
    track_bg = "#21262d" if is_dark else "#eaeef2"

    languages: list[dict[str, Any]] = stats["languages"]
    shown_langs = languages[:6]

    adaptive_palette = [
        primary,
        secondary,
        mix_hex(primary, secondary, 0.5),
        mix_hex(primary, text_main, 0.25),
        mix_hex(secondary, text_main, 0.28),
        mix_hex(primary, bg, 0.32),
        "#8b949e",
    ]

    width = 860
    height = 48
    bar_x, bar_y, bar_w, bar_h = 0, 6, width, 10

    bar_segments = []
    cx = float(bar_x)
    for idx, lang in enumerate(shown_langs):
        w = max(2.0, bar_w * (lang["pct"] / 100.0))
        if idx == len(shown_langs) - 1:
            w = max(0.0, (bar_x + bar_w) - cx)
        color = adaptive_palette[idx % len(adaptive_palette)]
        bar_segments.append(
            f'<rect x="{cx:.1f}" y="{bar_y}" width="{w:.1f}" height="{bar_h}" fill="{color}" />'
        )
        cx += w

    # Single compact horizontal legend row; tspans let the renderer compute exact glyph widths
    legend_items = []
    if shown_langs:
        slot_w = width / len(shown_langs)
        for idx, lang in enumerate(shown_langs):
            color = adaptive_palette[idx % len(adaptive_palette)]
            safe_name = html.escape(lang["name"])
            pct_str = f"{lang['pct']:.1f}%"
            anchor_x = idx * slot_w + slot_w / 2.0
            legend_items.append(
                f'<text x="{anchor_x:.1f}" y="37" text-anchor="middle">'
                f'<tspan fill="{color}" font-size="11">●</tspan>'
                f'<tspan dx="5" fill="{text_main}" font-family="{FONT_STACK}" font-size="12.5" font-weight="600">{safe_name}</tspan>'
                f'<tspan dx="5" fill="{text_muted}" font-family="{MONO_STACK}" font-size="11">{pct_str}</tspan>'
                f'</text>'
            )
    else:
        legend_items.append(
            f'<text x="{width / 2:.1f}" y="38" text-anchor="middle" fill="{text_muted}" font-family="{FONT_STACK}" font-size="12.5">No language data yet</text>'
        )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Language distribution">
  <defs>
    <clipPath id="langBarClip-{mode}">
      <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="5" ry="5" />
    </clipPath>
  </defs>

  <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="5" ry="5" fill="{track_bg}" />
  <g clip-path="url(#langBarClip-{mode})">
    {"".join(bar_segments)}
  </g>
  {"".join(legend_items)}
</svg>
"""


def _build_constellations(
    stars: list[tuple[int, int, int]],
    rng: random.Random,
    max_dist: float = 6.2,
    max_groups: int = 5,
    max_edges_per_group: int = 5,
    allow_pairs: bool = False,
) -> list[list[tuple[tuple[int, int], tuple[int, int]]]]:
    if len(stars) < 2:
        return []

    remaining = {(r, c) for r, c, _ in stars}
    level_map = {(r, c): lvl for r, c, lvl in stars}
    groups: list[list[tuple[tuple[int, int], tuple[int, int]]]] = []

    seeds = sorted(stars, key=lambda s: (-s[2], rng.random()))
    for sr, sc, _ in seeds:
        if len(groups) >= max_groups:
            break
        start = (sr, sc)
        if start not in remaining:
            continue
        visited = [start]
        remaining.remove(start)
        edges: list[tuple[tuple[int, int], tuple[int, int]]] = []
        target_edges = rng.randint(max(2, max_edges_per_group - 2), max_edges_per_group)

        while len(edges) < target_edges:
            best_edge = None
            best_score = max_dist
            for u in visited:
                for v in remaining:
                    d = math.hypot(u[0] - v[0], u[1] - v[1])
                    if 0.5 < d <= max_dist:
                        score = d * rng.uniform(0.92, 1.08)
                        if score < best_score:
                            best_score = score
                            best_edge = (u, v)
            if best_edge is None:
                break
            u, v = best_edge
            edges.append((u, v))
            visited.append(v)
            remaining.remove(v)

        if len(edges) >= 2:
            groups.append(edges)
        elif edges and (allow_pairs or level_map[edges[0][0]] >= 4 or level_map[edges[0][1]] >= 4):
            groups.append(edges)

    return groups


def _select_bright_stars(
    calendar_grid: list[list[int]],
    rows: int,
    cols: int,
) -> tuple[list[tuple[int, int, int]], float, int, int, bool]:
    active_by_level = {
        lvl: [
            (r, c, lvl)
            for r in range(rows)
            for c in range(cols)
            if calendar_grid[r][c] >= lvl
        ]
        for lvl in (4, 3, 2, 1)
    }
    total_active = len(active_by_level[1])
    total_cells = max(1, rows * cols)
    density = total_active / total_cells

    if total_active < 2:
        return [], 0.0, 0, 0, False

    if len(active_by_level[4]) >= 18:
        stars = active_by_level[4]
    elif len(active_by_level[3]) >= 10:
        stars = active_by_level[3]
    elif len(active_by_level[2]) >= 6:
        stars = active_by_level[2]
    else:
        stars = active_by_level[1]

    scale_x = cols / 53.0
    if total_active <= 15:
        max_dist = min(14.0, 10.5 * max(0.7, scale_x))
        max_groups = 2
        max_edges = 4
        allow_pairs = True
    elif density < 0.18:
        max_dist = 8.5 * max(0.8, scale_x)
        max_groups = 4
        max_edges = 5
        allow_pairs = True
    elif density < 0.45:
        max_dist = 6.2 * max(0.85, scale_x)
        max_groups = 5
        max_edges = 5
        allow_pairs = False
    else:
        max_dist = 4.6 * max(0.85, scale_x)
        max_groups = 5
        max_edges = 4
        allow_pairs = False

    return stars, max_dist, max_groups, max_edges, allow_pairs


def render_starfield_svg(
    calendar_grid: list[list[int]],
    dots: list[str],
    primary: str,
    secondary: str,
    mode: str,
    seed: int | None = None,
) -> str:
    rows = len(calendar_grid)
    cols = len(calendar_grid[0]) if rows else 0
    if rows == 0 or cols == 0:
        return ""

    rng = random.Random(seed)
    is_dark = mode == "dark"
    width = 860
    pad_x = 12
    pad_y = 16
    gap = 3
    cell = (width - 2 * pad_x - (cols - 1) * gap) / cols
    grid_h = rows * cell + (rows - 1) * gap
    height = int(math.ceil(pad_y * 2 + grid_h))
    radius = max(1.8, cell * 0.24)

    def center(r: int, c: int) -> tuple[float, float]:
        x = pad_x + c * (cell + gap) + cell / 2.0
        y = pad_y + r * (cell + gap) + cell / 2.0
        return x, y

    bg_glow_color = primary
    line_color = secondary if is_dark else primary
    glint_color = secondary if is_dark else primary
    empty_fill = dots[0]
    empty_opacity = "0.52" if is_dark else "0.65"

    bright_stars, max_dist, max_groups, max_edges, allow_pairs = _select_bright_stars(
        calendar_grid, rows, cols
    )
    constellations = _build_constellations(
        bright_stars,
        rng=rng,
        max_dist=max_dist,
        max_groups=max_groups,
        max_edges_per_group=max_edges,
        allow_pairs=allow_pairs,
    )

    star_nodes_in_constellation: set[tuple[int, int]] = set()
    for group in constellations:
        for u, v in group:
            star_nodes_in_constellation.add(u)
            star_nodes_in_constellation.add(v)

    max_glints = 22
    highest_level = max((calendar_grid[r][c] for r in range(rows) for c in range(cols)), default=0)
    glint_candidates: list[tuple[int, int, int]] = []
    for r in range(rows):
        for c in range(cols):
            lvl = calendar_grid[r][c]
            if lvl <= 0:
                continue
            if lvl >= max(2, highest_level) or (
                (r, c) in star_nodes_in_constellation and lvl >= max(1, highest_level - 1)
            ):
                glint_candidates.append((r, c, lvl))
    glint_candidates.sort(key=lambda s: (-s[2], 0 if (s[0], s[1]) in star_nodes_in_constellation else 1, rng.random()))
    glint_set = {(r, c) for r, c, _ in glint_candidates[:max_glints]}

    rects: list[str] = []
    glints: list[str] = []

    for r in range(rows):
        y = pad_y + r * (cell + gap)
        for c in range(cols):
            x = pad_x + c * (cell + gap)
            lvl = calendar_grid[r][c]

            if lvl == 0:
                rects.append(
                    f'<rect x="{x:.1f}" y="{y:.1f}" width="{cell:.2f}" height="{cell:.2f}" rx="{radius:.2f}" fill="{empty_fill}" opacity="{empty_opacity}" />'
                )
                continue

            dur = rng.uniform(3.4, 6.8) if lvl <= 2 else rng.uniform(5.0, 8.8)
            delay = -rng.uniform(0.0, dur)
            cls = f"tw-{mode}-{min(4, lvl)}"
            fill = dots[min(4, lvl)]
            filter_attr = f' filter="url(#softGlow-{mode})"' if (lvl >= max(3, highest_level) and is_dark) else ""

            rects.append(
                f'<rect class="{cls}" x="{x:.1f}" y="{y:.1f}" width="{cell:.2f}" height="{cell:.2f}" rx="{radius:.2f}" fill="{fill}"{filter_attr} style="animation-duration:{dur:.2f}s;animation-delay:{delay:.2f}s" />'
            )

            if (r, c) in glint_set:
                cx, cy = center(r, c)
                s = cell * (0.46 if lvl >= highest_level else 0.34)
                s_in = s * 0.20
                gdur = rng.uniform(4.4, 8.2)
                gdelay = -rng.uniform(0.0, gdur)
                path = (
                    f"M{cx:.1f},{cy - s:.1f} "
                    f"L{cx + s_in:.1f},{cy - s_in:.1f} "
                    f"L{cx + s:.1f},{cy:.1f} "
                    f"L{cx + s_in:.1f},{cy + s_in:.1f} "
                    f"L{cx:.1f},{cy + s:.1f} "
                    f"L{cx - s_in:.1f},{cy + s_in:.1f} "
                    f"L{cx - s:.1f},{cy:.1f} "
                    f"L{cx - s_in:.1f},{cy - s_in:.1f} Z"
                )
                glints.append(
                    f'<path class="glint-{mode}" d="{path}" fill="{glint_color}" style="transform-origin:{cx:.1f}px {cy:.1f}px;animation-duration:{gdur:.2f}s;animation-delay:{gdelay:.2f}s" />'
                )

    dust_els: list[str] = []
    dust_count = 10 if len(bright_stars) < 8 else rng.randint(4, 7)
    for _ in range(dust_count):
        dx = rng.uniform(18.0, width - 18.0)
        dy = rng.uniform(6.0, height - 6.0)
        dr = rng.uniform(0.7, 1.35)
        ddur = rng.uniform(4.0, 9.0)
        ddelay = -rng.uniform(0.0, ddur)
        dust_els.append(
            f'<circle class="dust-{mode}" cx="{dx:.1f}" cy="{dy:.1f}" r="{dr:.2f}" '
            f'fill="{glint_color}" style="animation-duration:{ddur:.2f}s;animation-delay:{ddelay:.2f}s" />'
        )

    const_els: list[str] = []
    const_css: list[str] = []
    cycle_s = 14.0
    order = list(range(len(constellations)))
    rng.shuffle(order)
    num_groups = max(1, len(constellations))
    for slot_idx, g_idx in enumerate(order):
        group = constellations[g_idx]
        g_start = (slot_idx / num_groups) * 60.0 + rng.uniform(0.0, 5.0)
        draw_end = g_start + 12.0
        hold_end = g_start + 32.0
        fade_end = g_start + 44.0

        if fade_end > 98.0:
            shift = fade_end - 96.0
            g_start = max(1.0, g_start - shift)
            draw_end -= shift
            hold_end -= shift
            fade_end -= shift

        const_css.append(
            f"@keyframes cg-{mode}-{g_idx}{{"
            f"0%,{g_start:.1f}%{{stroke-dashoffset:1;opacity:0}}"
            f"{draw_end:.1f}%{{stroke-dashoffset:0;opacity:{'0.68' if is_dark else '0.52'}}}"
            f"{hold_end:.1f}%{{stroke-dashoffset:0;opacity:{'0.62' if is_dark else '0.46'}}}"
            f"{fade_end:.1f}%,100%{{stroke-dashoffset:0;opacity:0}}"
            f"}}"
            f".cg-{mode}-{g_idx}{{animation:cg-{mode}-{g_idx} {cycle_s:.1f}s ease-in-out infinite}}"
        )
        for u, v in group:
            x1, y1 = center(u[0], u[1])
            x2, y2 = center(v[0], v[1])
            const_els.append(
                f'<line class="cg-{mode}-{g_idx}" pathLength="1" stroke-dasharray="1" '
                f'x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                f'stroke="{line_color}" stroke-width="1.15" stroke-linecap="round" />'
            )

    meteor_count = 2 if rng.random() < 0.55 else 1
    meteor_css: list[str] = []
    meteor_els: list[str] = []
    meteor_defs: list[str] = []
    base_opacity = 0.88 if is_dark else 0.56

    for m_idx in range(meteor_count):
        left_to_right = rng.random() < 0.72
        angle_mag = rng.uniform(7.5, 19.0)
        angle = angle_mag if left_to_right else -angle_mag
        trail_len = rng.uniform(90.0, 145.0) if m_idx == 0 else rng.uniform(65.0, 105.0)
        thickness = rng.uniform(1.5, 2.0) if m_idx == 0 else rng.uniform(1.0, 1.35)
        m_opacity = base_opacity if m_idx == 0 else base_opacity * 0.62

        travel_y = math.tan(math.radians(angle_mag)) * (width + trail_len * 2)
        start_y = rng.uniform(-12.0, height * 0.45)
        end_y = start_y + travel_y * 0.78

        if left_to_right:
            start_x = -trail_len - rng.uniform(10.0, 90.0)
            end_x = width + rng.uniform(30.0, 120.0)
            grad_x1, grad_x2 = "0%", "100%"
        else:
            start_x = width + rng.uniform(20.0, 90.0)
            end_x = -trail_len - rng.uniform(30.0, 110.0)
            grad_x1, grad_x2 = "100%", "0%"

        if m_idx == 0:
            t0 = rng.uniform(12.0, 62.0)
        else:
            t0 = rng.uniform(6.0, 30.0) if meteor_count > 1 else 64.0
        t_in = t0 + 2.2
        t_end = min(96.0, t0 + rng.uniform(11.0, 16.0))

        mid_x = start_x + (end_x - start_x) * 0.14
        mid_y = start_y + (end_y - start_y) * 0.14

        meteor_defs.append(
            f'<linearGradient id="meteorGrad-{mode}-{m_idx}" x1="{grad_x1}" y1="0%" x2="{grad_x2}" y2="0%">'
            f'<stop offset="0%" stop-color="{secondary}" stop-opacity="0" />'
            f'<stop offset="72%" stop-color="{primary}" stop-opacity="0.7" />'
            f'<stop offset="100%" stop-color="{secondary}" stop-opacity="1" />'
            f'</linearGradient>'
        )
        meteor_css.append(
            f"@keyframes meteor-{mode}-{m_idx}{{"
            f"0%,{t0:.1f}%{{opacity:0;transform:translate({start_x:.1f}px,{start_y:.1f}px) rotate({angle:.1f}deg)}}"
            f"{t_in:.1f}%{{opacity:{m_opacity:.2f};transform:translate({mid_x:.1f}px,{mid_y:.1f}px) rotate({angle:.1f}deg)}}"
            f"{t_end:.1f}%,100%{{opacity:0;transform:translate({end_x:.1f}px,{end_y:.1f}px) rotate({angle:.1f}deg)}}"
            f"}}"
            f".meteor-{mode}-{m_idx}{{animation:meteor-{mode}-{m_idx} {cycle_s:.1f}s ease-out infinite}}"
        )
        meteor_els.append(
            f'<rect class="meteor-{mode}-{m_idx}" x="0" y="0" width="{trail_len:.1f}" '
            f'height="{thickness:.2f}" rx="{thickness / 2:.2f}" fill="url(#meteorGrad-{mode}-{m_idx})" />'
        )

    ambient_bg_opacity = "0.09" if is_dark else "0.06"
    dust_peak_opacity = "0.55" if is_dark else "0.35"

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Starfield contribution calendar">
  <defs>
    <radialGradient id="skyWash-{mode}" cx="{rng.randint(32, 68)}%" cy="{rng.randint(35, 65)}%" r="60%">
      <stop offset="0%" stop-color="{bg_glow_color}" stop-opacity="{ambient_bg_opacity}" />
      <stop offset="100%" stop-color="{bg_glow_color}" stop-opacity="0" />
    </radialGradient>
    {"".join(meteor_defs)}
    <filter id="softGlow-{mode}" x="-60%" y="-60%" width="220%" height="220%">
      <feGaussianBlur stdDeviation="2.2" result="blur" />
      <feMerge>
        <feMergeNode in="blur" />
        <feMergeNode in="SourceGraphic" />
      </feMerge>
    </filter>
    <clipPath id="skyClip-{mode}">
      <rect x="0" y="0" width="{width}" height="{height}" rx="10" />
    </clipPath>
  </defs>
  <style>
    @keyframes tw1-{mode}{{0%,100%{{opacity:0.42}}50%{{opacity:0.95}}}}
    @keyframes tw2-{mode}{{0%,100%{{opacity:0.55}}50%{{opacity:1.0}}}}
    @keyframes tw3-{mode}{{0%,100%{{opacity:0.72}}50%{{opacity:1.0}}}}
    @keyframes tw4-{mode}{{0%,100%{{opacity:0.86}}50%{{opacity:1.0}}}}
    .tw-{mode}-1{{animation:tw1-{mode} ease-in-out infinite}}
    .tw-{mode}-2{{animation:tw2-{mode} ease-in-out infinite}}
    .tw-{mode}-3{{animation:tw3-{mode} ease-in-out infinite}}
    .tw-{mode}-4{{animation:tw4-{mode} ease-in-out infinite}}

    @keyframes dust-{mode}{{0%,100%{{opacity:0.08}}50%{{opacity:{dust_peak_opacity}}}}}
    .dust-{mode}{{animation:dust-{mode} ease-in-out infinite}}

    @keyframes glint-{mode}{{
      0%,100%{{opacity:0;transform:scale(0.35)}}
      42%{{opacity:0;transform:scale(0.35)}}
      52%{{opacity:0.95;transform:scale(1.12)}}
      62%{{opacity:0.2;transform:scale(0.6)}}
      72%{{opacity:0;transform:scale(0.35)}}
    }}
    .glint-{mode}{{animation:glint-{mode} ease-in-out infinite}}

    {"".join(meteor_css)}
    {"".join(const_css)}
  </style>

  <g clip-path="url(#skyClip-{mode})">
    <rect x="0" y="0" width="{width}" height="{height}" fill="url(#skyWash-{mode})" />
    <g>{"".join(dust_els)}</g>
    {"".join(rects)}
    <g>{"".join(const_els)}</g>
    <g>{"".join(glints)}</g>
    {"".join(meteor_els)}
  </g>
</svg>
"""


def main() -> int:
    username = os.environ.get("GITHUB_USERNAME") or os.environ.get("GITHUB_REPOSITORY_OWNER") or "|GriB28|"
    token = os.environ.get("GITHUB_TOKEN") or None
    out_dir = Path(os.environ.get("OUTPUT_DIR") or DEFAULT_OUTPUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)

    if token:
        try:
            stats = fetch_stats_graphql(username, token)
        except Exception as exc:
            print(f"[warn] GraphQL failed ({exc}), falling back to REST API", file=sys.stderr)
            stats = fetch_stats_rest_fallback(username)
    else:
        stats = fetch_stats_rest_fallback(username)

    avatar_bytes = http_get_bytes(stats["avatar_url"])
    palette = extract_palette_from_avatar(avatar_bytes)

    (out_dir / "banner-dark.svg").write_text(
        render_banner_svg(username, palette["primary_dark"], palette["secondary_dark"], "dark"),
        encoding="utf-8",
    )
    (out_dir / "banner-light.svg").write_text(
        render_banner_svg(username, palette["primary_light"], palette["secondary_light"], "light"),
        encoding="utf-8",
    )

    (out_dir / "stats-dark.svg").write_text(
        render_stats_svg(stats, palette["primary_dark"], palette["secondary_dark"], "dark"),
        encoding="utf-8",
    )
    (out_dir / "stats-light.svg").write_text(
        render_stats_svg(stats, palette["primary_light"], palette["secondary_light"], "light"),
        encoding="utf-8",
    )

    cal_grid = stats.get("calendar_grid", [])
    if cal_grid:
        seed_env = os.environ.get("STARFIELD_SEED")
        star_seed = int(seed_env) if seed_env is not None else random.SystemRandom().randint(0, 2**31 - 1)
        (out_dir / "stars-dark.svg").write_text(
            render_starfield_svg(cal_grid, palette["dots_dark_list"], palette["primary_dark"], palette["secondary_dark"], "dark", seed=star_seed),
            encoding="utf-8",
        )
        (out_dir / "stars-light.svg").write_text(
            render_starfield_svg(cal_grid, palette["dots_light_list"], palette["primary_light"], palette["secondary_light"], "light", seed=star_seed),
            encoding="utf-8",
        )

    print(f"Generated assets for {username} (source: {stats['source']})")
    print(f"  dark palette : primary={palette['primary_dark']} secondary={palette['secondary_dark']}")
    print(f"  light palette: primary={palette['primary_light']} secondary={palette['secondary_light']}")
    if cal_grid:
        print(f"  starfield    : seed={star_seed}")
    langs_summary = ", ".join(f"{l['name']} {l['pct']:.1f}%" for l in stats["languages"])
    print(f"  top langs    : {langs_summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
