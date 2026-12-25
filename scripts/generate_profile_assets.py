#!/usr/bin/env python3


from __future__ import annotations

import colorsys
import html
import io
import json
import math
import os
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


def hue_distance(h1: float, h2: float) -> float:
    d = abs(h1 - h2)
    return min(d, 1.0 - d)


def tune_hsl(rgb: tuple[float, float, float], sat_range: tuple[float, float], light_range: tuple[float, float]) -> str:
    r, g, b = rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    s = max(sat_range[0], min(sat_range[1], s))
    l = max(light_range[0], min(light_range[1], l))
    nr, ng, nb = colorsys.hls_to_rgb(h, l, s)
    return rgb_to_hex(round(nr * 255), round(ng * 255), round(nb * 255))


def extract_palette_from_avatar(avatar_bytes: bytes) -> dict[str, Any]:
    img = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
    img = img.resize((64, 64), Image.Resampling.LANCZOS)

    num_bins = 24  # 15° per bin
    bin_weight = [0.0] * num_bins
    bin_rgb_sum = [[0.0, 0.0, 0.0] for _ in range(num_bins)]
    bin_hue_sum = [0.0] * num_bins

    pixels = img.get_flattened_data() if hasattr(img, "get_flattened_data") else img.getdata()
    for r, g, b, a in pixels:
        if a < 128:
            continue
        rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
        h, s, v = colorsys.rgb_to_hsv(rf, gf, bf)
        if v < 0.14 or (s < 0.16 and v > 0.85) or s < 0.15:
            continue
        weight = (s ** 1.25) * (1.0 - abs(v - 0.62) * 0.85)
        if weight <= 0.0:
            continue
        idx = int(h * num_bins) % num_bins
        bin_weight[idx] += weight
        bin_rgb_sum[idx][0] += r * weight
        bin_rgb_sum[idx][1] += g * weight
        bin_rgb_sum[idx][2] += b * weight
        bin_hue_sum[idx] += h * weight

    ranked = sorted(
        [(w, i) for i, w in enumerate(bin_weight) if w > 0],
        reverse=True,
    )

    if not ranked:
        primary_rgb = (59.0, 130.0, 246.0)
        secondary_rgb = (139.0, 92.0, 246.0)
    else:
        p_idx = ranked[0][1]
        p_w = bin_weight[p_idx]
        primary_rgb = (
            bin_rgb_sum[p_idx][0] / p_w,
            bin_rgb_sum[p_idx][1] / p_w,
            bin_rgb_sum[p_idx][2] / p_w,
        )
        p_hue = bin_hue_sum[p_idx] / p_w

        secondary_rgb = None
        for w, idx in ranked[1:]:
            s_hue = bin_hue_sum[idx] / w
            if hue_distance(p_hue, s_hue) >= 0.095:  # ~34° apart
                secondary_rgb = (
                    bin_rgb_sum[idx][0] / w,
                    bin_rgb_sum[idx][1] / w,
                    bin_rgb_sum[idx][2] / w,
                )
                break

        if secondary_rgb is None:
            h, l, s = colorsys.rgb_to_hls(*(c / 255.0 for c in primary_rgb))
            nr, ng, nb = colorsys.hls_to_rgb((h + 0.133) % 1.0, l, max(0.55, s))
            secondary_rgb = (nr * 255.0, ng * 255.0, nb * 255.0)

    primary_dark = tune_hsl(primary_rgb, (0.58, 0.85), (0.58, 0.70))
    secondary_dark = tune_hsl(secondary_rgb, (0.60, 0.88), (0.62, 0.74))

    primary_light = tune_hsl(primary_rgb, (0.55, 0.82), (0.38, 0.50))
    secondary_light = tune_hsl(secondary_rgb, (0.58, 0.85), (0.40, 0.52))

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
        "snake_dark": secondary_dark,
        "snake_light": secondary_light,
        "dots_dark": ",".join(dots_dark),
        "dots_light": ",".join(dots_light),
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

    monthly_map: dict[str, int] = defaultdict(int)
    for week in col["contributionCalendar"]["weeks"]:
        for day in week["contributionDays"]:
            ym = day["date"][:7]  # YYYY-MM
            monthly_map[ym] += day["contributionCount"]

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
    }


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
    subtitle: str,
    primary: str,
    secondary: str,
    mode: str,
) -> str:
    is_dark = mode == "dark"
    card_bg = "#0d1117" if is_dark else "#ffffff"
    border = "#30363d" if is_dark else "#d0d7de"
    text_main = "#ffffff"
    text_sub = "rgba(255,255,255,0.88)"
    overlay_opacity = "0.22" if is_dark else "0.18"
    grad_start = mix_hex(primary, card_bg, 0.08 if is_dark else 0.0)
    grad_end = mix_hex(secondary, card_bg, 0.10 if is_dark else 0.0)

    safe_user = html.escape(username)
    safe_sub = html.escape(subtitle)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="860" height="190" viewBox="0 0 860 190" role="img" aria-label="{safe_user}">
  <defs>
    <linearGradient id="bgGrad-{mode}" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{grad_start}" />
      <stop offset="100%" stop-color="{grad_end}" />
    </linearGradient>
    <linearGradient id="waveGrad-{mode}" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{secondary}" stop-opacity="0.45" />
      <stop offset="100%" stop-color="{primary}" stop-opacity="0.25" />
    </linearGradient>
    <clipPath id="cardClip-{mode}">
      <rect x="0.5" y="0.5" width="859" height="189" rx="14" ry="14" />
    </clipPath>
    <pattern id="dotGrid-{mode}" width="24" height="24" patternUnits="userSpaceOnUse">
      <circle cx="2" cy="2" r="1.2" fill="#ffffff" fill-opacity="0.14" />
    </pattern>
  </defs>

  <g clip-path="url(#cardClip-{mode})">
    <rect width="860" height="190" fill="url(#bgGrad-{mode})" />
    <rect width="860" height="190" fill="url(#dotGrid-{mode})" />

    <circle cx="110" cy="40" r="120" fill="#ffffff" fill-opacity="0.06" />
    <circle cx="760" cy="150" r="150" fill="{secondary}" fill-opacity="{overlay_opacity}" />

    <path d="M0,138 C160,178 300,104 460,138 C620,172 740,116 860,144 L860,190 L0,190 Z" fill="#000000" fill-opacity="0.12" />
    <path d="M0,152 C190,120 340,184 520,148 C680,118 780,162 860,148 L860,190 L0,190 Z" fill="url(#waveGrad-{mode})" />
    <path d="M0,166 C220,142 380,188 580,158 C720,138 800,172 860,162 L860,190 L0,190 Z" fill="{card_bg}" fill-opacity="0.22" />

    <text x="430" y="96" text-anchor="middle" fill="{text_main}" font-family="{FONT_STACK}" font-size="48" font-weight="800" letter-spacing="1.5">{safe_user}</text>
    <text x="430" y="128" text-anchor="middle" fill="{text_sub}" font-family="{MONO_STACK}" font-size="14" font-weight="500" letter-spacing="0.8">{safe_sub}</text>
  </g>

  <rect x="0.5" y="0.5" width="859" height="189" rx="14" ry="14" fill="none" stroke="{border}" stroke-opacity="0.55" />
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
    panel_bg = "#161b22" if is_dark else "#f6f8fa"
    border = "#30363d" if is_dark else "#d0d7de"
    text_main = "#e6edf3" if is_dark else "#1f2328"
    text_muted = "#8b949e" if is_dark else "#656d76"
    track_bg = "#21262d" if is_dark else "#eaeef2"

    languages: list[dict[str, Any]] = stats["languages"]
    months: list[dict[str, Any]] = stats["months"]
    total_val = stats["total_contributions"]
    metric_label = stats["metric_label"]

    adaptive_palette = [
        primary,
        secondary,
        mix_hex(primary, secondary, 0.5),
        mix_hex(primary, text_main, 0.25),
        mix_hex(secondary, text_main, 0.28),
        mix_hex(primary, bg, 0.32),
        "#8b949e",
    ]

    bar_x, bar_y, bar_w, bar_h = 28, 78, 382, 14
    bar_segments = []
    cx = float(bar_x)
    for idx, lang in enumerate(languages):
        w = max(2.0, bar_w * (lang["pct"] / 100.0))
        if idx == len(languages) - 1:
            w = max(0.0, (bar_x + bar_w) - cx)
        color = adaptive_palette[idx % len(adaptive_palette)]
        bar_segments.append(
            f'<rect x="{cx:.1f}" y="{bar_y}" width="{w:.1f}" height="{bar_h}" fill="{color}" />'
        )
        cx += w

    legend_items = []
    for idx, lang in enumerate(languages[:6]):
        col = idx % 2
        row = idx // 2
        lx = 28 + col * 195
        ly = 122 + row * 40
        color = adaptive_palette[idx % len(adaptive_palette)]
        safe_name = html.escape(lang["name"])
        pct_str = f"{lang['pct']:.1f}%"
        legend_items.append(
            f'<g transform="translate({lx},{ly})">'
            f'<circle cx="6" cy="6" r="5" fill="{color}" />'
            f'<text x="18" y="10" fill="{text_main}" font-family="{FONT_STACK}" font-size="13" font-weight="600">{safe_name}</text>'
            f'<text x="18" y="26" fill="{text_muted}" font-family="{MONO_STACK}" font-size="11">{pct_str}</text>'
            f'</g>'
        )

    if not languages:
        legend_items.append(
            f'<text x="28" y="132" fill="{text_muted}" font-family="{FONT_STACK}" font-size="13">No language data yet</text>'
        )

    chart_x, chart_y, chart_w, chart_h = 456, 78, 376, 134
    max_count = max([m["count"] for m in months] + [1])
    slot_w = chart_w / 12.0
    bw = slot_w * 0.58

    month_bars = []
    for idx, m in enumerate(months):
        frac = m["count"] / max_count
        bh = max(4.0 if m["count"] > 0 else 2.0, (chart_h - 14) * frac)
        bx = chart_x + idx * slot_w + (slot_w - bw) / 2.0
        by = chart_y + chart_h - bh
        color = mix_hex(primary, secondary, idx / 11.0) if m["count"] > 0 else track_bg
        month_bars.append(
            f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="4" fill="{color}" />'
            f'<text x="{bx + bw / 2:.1f}" y="{chart_y + chart_h + 18}" text-anchor="middle" fill="{text_muted}" font-family="{MONO_STACK}" font-size="10">{m["label"]}</text>'
        )

    badge_text = html.escape(f"{total_val:,} {metric_label}")
    badge_w = max(124, len(badge_text) * 7.8 + 26)
    badge_x = 832 - badge_w

    title_text = "Languages &amp; Activity · Last 12 Months"

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="860" height="264" viewBox="0 0 860 264" role="img" aria-label="Languages and activity statistics">
  <defs>
    <clipPath id="langBarClip-{mode}">
      <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="7" ry="7" />
    </clipPath>
  </defs>

  <rect x="0.5" y="0.5" width="859" height="263" rx="14" ry="14" fill="{bg}" stroke="{border}" />

  <!-- Header -->
  <circle cx="34" cy="36" r="5" fill="{primary}" />
  <text x="48" y="41" fill="{text_main}" font-family="{FONT_STACK}" font-size="16" font-weight="700">{title_text}</text>

  <rect x="{badge_x:.1f}" y="22" width="{badge_w:.1f}" height="26" rx="13" fill="{panel_bg}" stroke="{primary}" stroke-opacity="0.55" />
  <text x="{badge_x + badge_w / 2:.1f}" y="39" text-anchor="middle" fill="{text_main}" font-family="{MONO_STACK}" font-size="11.5" font-weight="600">{badge_text}</text>

  <!-- Subtle divider -->
  <line x1="28" y1="60" x2="832" y2="60" stroke="{border}" stroke-opacity="0.55" />

  <!-- Left panel: Languages -->
  <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="7" ry="7" fill="{track_bg}" />
  <g clip-path="url(#langBarClip-{mode})">
    {"".join(bar_segments)}
  </g>
  {"".join(legend_items)}

  <!-- Vertical separator -->
  <line x1="434" y1="78" x2="434" y2="236" stroke="{border}" stroke-opacity="0.55" />

  <!-- Right panel: 12-month activity -->
  <line x1="{chart_x}" y1="{chart_y + chart_h}" x2="{chart_x + chart_w}" y2="{chart_y + chart_h}" stroke="{border}" stroke-opacity="0.7" />
  {"".join(month_bars)}
</svg>
"""


def write_github_output(values: dict[str, str]) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with open(out_path, "a", encoding="utf-8") as fh:
        for k, v in values.items():
            fh.write(f"{k}={v}\n")


def main() -> int:
    username = os.environ.get("GITHUB_USERNAME") or os.environ.get("GITHUB_REPOSITORY_OWNER") or "GriB28"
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

    top_langs = [lang["name"] for lang in stats["languages"][:3]]
    subtitle = os.environ.get("BANNER_SUBTITLE") or (" · ".join(top_langs) if top_langs else "developer")

    (out_dir / "banner-dark.svg").write_text(
        render_banner_svg(username, subtitle, palette["primary_dark"], palette["secondary_dark"], "dark"),
        encoding="utf-8",
    )
    (out_dir / "banner-light.svg").write_text(
        render_banner_svg(username, subtitle, palette["primary_light"], palette["secondary_light"], "light"),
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

    gh_outputs = {
        "primary_dark": palette["primary_dark"],
        "secondary_dark": palette["secondary_dark"],
        "primary_light": palette["primary_light"],
        "secondary_light": palette["secondary_light"],
        "snake_dark": palette["snake_dark"],
        "snake_light": palette["snake_light"],
        "dots_dark": palette["dots_dark"],
        "dots_light": palette["dots_light"],
    }
    write_github_output(gh_outputs)

    print(f"Generated assets for {username} (source: {stats['source']})")
    print(f"  dark palette : primary={palette['primary_dark']} secondary={palette['secondary_dark']}")
    print(f"  light palette: primary={palette['primary_light']} secondary={palette['secondary_light']}")
    print(f"  dots_dark    : {palette['dots_dark']}")
    print(f"  dots_light   : {palette['dots_light']}")
    langs_summary = ", ".join(f"{l['name']} {l['pct']:.1f}%" for l in stats["languages"])
    print(f"  top langs    : {langs_summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
