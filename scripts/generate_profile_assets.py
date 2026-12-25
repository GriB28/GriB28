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
    primary: str,
    secondary: str,
    mode: str,
) -> str:
    safe_user = html.escape(username)
    grad_id = f"textGrad-{mode}"

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="860" height="88" viewBox="0 0 860 88" role="img" aria-label="{safe_user}">
  <defs>
    <linearGradient id="{grad_id}" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{primary}" />
      <stop offset="100%" stop-color="{secondary}" />
    </linearGradient>
  </defs>

  <text x="430" y="54" text-anchor="middle" fill="url(#{grad_id})" font-family="{FONT_STACK}" font-size="52" font-weight="800" letter-spacing="2">{safe_user}</text>
  <rect x="378" y="68" width="104" height="3" rx="1.5" fill="url(#{grad_id})" opacity="0.85" />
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


def write_github_output(values: dict[str, str]) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with open(out_path, "a", encoding="utf-8") as fh:
        for k, v in values.items():
            fh.write(f"{k}={v}\n")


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
