#!/usr/bin/env python3
"""
sync_awesome_list.py
Autonomous Synchronizer for the Awesome Autonomous Weapons Systems (LAWS) Repository.
Fetches verified dossiers and legal analyses from aviperera.com, categorizes them,
and injects rich backlinks into the Awesome List.
"""

import os
import sys
import json
import html
import random
import re
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

WP_POSTS_BASE = "https://aviperera.com/wp-json/wp/v2/posts?per_page=25&_fields=id,link,title,excerpt,categories,tags"
RSS_FALLBACK_URL = "https://aviperera.com/feed/"
ARCHIVE_MIRROR_URL = "https://raw.githubusercontent.com/a-vip/avi-research-archive/main/docs/posts_index.json"
README_PATH = os.path.join(os.path.dirname(__file__), "..", "README.md")
CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
)

CATEGORY_KEYWORDS = {
    "systems": [
        "v-bat", "switchblade", "smash", "reaper", "drone", "munitions", "vision 60",
        "phantom", "arcv", "ugv", "uav", "ghost bat", "lavender", "gospel", "shahed",
        "lancet", "anduril", "shield ai", "palantir", "loitering",
    ],
    "humanoids": ["humanoid", "combat mod", "fuxi", "skybot", "unitree", "alex ballistic", "robotics", "ihmc"],
    "legal_policy": [
        "meaningful human control", "mhc", "bankruptcy", "guardrail", "livestream",
        "compliance", "geneva", "ihl", "treaty", "columbus", "extremism", "sovereignty",
        "myth", "ccw", "tpnw", "article 36", "martens", "human-in-the-loop",
    ],
}

_ORIG_GETADDRINFO = socket.getaddrinfo
_IPV4_PATCHED = False


def _enable_ipv4_preferred() -> None:
    global _IPV4_PATCHED
    if _IPV4_PATCHED:
        return

    def _ipv4_first(host, port, family=0, type=0, proto=0, flags=0):
        res = _ORIG_GETADDRINFO(host, port, family, type, proto, flags)
        ipv4 = [r for r in res if r[0] == socket.AF_INET]
        return ipv4 if ipv4 else res

    socket.getaddrinfo = _ipv4_first  # type: ignore[assignment]
    _IPV4_PATCHED = True


def _fetch_text(url: str, accept: str = "application/json,text/xml;q=0.9,*/*;q=0.8", timeout: int = 20, retries: int = 3) -> str:
    last_err = ""
    if shutil.which("curl"):
        for attempt in range(1, retries + 1):
            cmd = [
                "curl", "-4", "-sS", "-L", "--http2", "--compressed",
                "--max-time", str(timeout),
                "-H", f"User-Agent: {CHROME_UA}",
                "-H", f"Accept: {accept}",
                "-H", "Accept-Language: en-US,en;q=0.9",
                "-w", "\n__HTTP_CODE__:%{http_code}",
                url,
            ]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 10, encoding="utf-8", errors="replace")
                out = proc.stdout or ""
                if "__HTTP_CODE__:" in out:
                    body, code_str = out.rsplit("\n__HTTP_CODE__:", 1)
                    code = int(code_str.strip() or "0")
                    if 200 <= code < 300 and body.strip():
                        return body
                    last_err = f"curl HTTP {code}"
                    if code == 404:
                        raise RuntimeError(last_err)
                else:
                    last_err = (proc.stderr or f"curl rc={proc.returncode}").strip()
            except Exception as exc:
                last_err = str(exc)
            if attempt < retries:
                time.sleep(1.5 * attempt + random.uniform(0.2, 0.8))

    _enable_ipv4_preferred()
    req = urllib.request.Request(url, headers={
        "User-Agent": CHROME_UA,
        "Accept": accept,
        "Accept-Language": "en-US,en;q=0.9",
    })
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            last_err = f"urllib HTTP {e.code}"
            if e.code == 404 or attempt == retries:
                raise RuntimeError(last_err) from e
        except Exception as e:
            last_err = str(e)
            if attempt == retries:
                raise RuntimeError(last_err) from e
        time.sleep(1.5 * attempt + random.uniform(0.2, 0.8))
    raise RuntimeError(last_err or "fetch failed")


def clean_html(text: str) -> str:
    clean = re.sub(r"<[^>]+>", "", text)
    return html.unescape(clean).strip()


def fetch_dossiers() -> list:
    # Tier 1: Paginated WordPress REST API (per_page=25 avoids hcdn bursts)
    try:
        items = []
        for page in range(1, 10):
            url = f"{WP_POSTS_BASE}&page={page}"
            try:
                raw = _fetch_text(url, accept="application/json", timeout=20, retries=2)
            except Exception as exc:
                if page > 1 and "400" in str(exc):
                    break
                raise
            data = json.loads(raw)
            if not isinstance(data, list) or not data:
                break
            for post in data:
                title = clean_html(post.get("title", {}).get("rendered", ""))
                link = post.get("link", "").strip()
                raw_excerpt = post.get("excerpt", {}).get("rendered", "")
                excerpt = clean_html(raw_excerpt)[:160] + "..." if raw_excerpt else ""
                if title and link:
                    items.append({"title": title, "link": link, "excerpt": excerpt})
            if len(data) < 25:
                break
            time.sleep(0.5)
        if items:
            print(f"[OK] Tier 1 (WP REST): fetched {len(items)} published dossiers from aviperera.com")
            return items
    except Exception as e:
        print(f"[warn] Tier 1 (WP REST) failed: {e}")

    # Tier 2: RSS feed fallback
    try:
        xml_text = _fetch_text(RSS_FALLBACK_URL, accept="application/rss+xml,text/xml;q=0.9", timeout=20, retries=2)
        root = ET.fromstring(xml_text)
        items = []
        for entry in root.findall(".//item"):
            title = clean_html(entry.findtext("title") or "")
            link = (entry.findtext("link") or "").strip()
            raw_desc = entry.findtext("description") or ""
            excerpt = clean_html(raw_desc)[:160] + "..." if raw_desc else ""
            if title and link:
                items.append({"title": title, "link": link, "excerpt": excerpt})
        if items:
            print(f"[OK] Tier 2 (RSS): fetched {len(items)} dossiers from /feed/")
            return items
    except Exception as e:
        print(f"[warn] Tier 2 (RSS) failed: {e}")

    # Tier 3: GitHub CDN mirror (avi-research-archive/docs/posts_index.json)
    try:
        raw = _fetch_text(ARCHIVE_MIRROR_URL, accept="application/json", timeout=20, retries=2)
        mirror = json.loads(raw)
        items = [
            {
                "title": clean_html(p.get("title", "")),
                "link": (p.get("link") or "").strip(),
                "excerpt": clean_html(p.get("excerpt", ""))[:160],
            }
            for p in mirror.get("posts", [])
            if p.get("title") and p.get("link")
        ]
        if items:
            print(f"[OK] Tier 3 (GitHub Mirror): loaded {len(items)} dossiers from avi-research-archive")
            return items
    except Exception as e:
        print(f"[warn] Tier 3 (GitHub Mirror) failed: {e}")

    return []

def categorize_posts(posts: list) -> dict:
    buckets = {
        "systems": [],
        "humanoids": [],
        "legal_policy": []
    }
    
    for p in posts:
        title_lower = p["title"].lower()
        categorized = False
        
        for k in CATEGORY_KEYWORDS["humanoids"]:
            if k in title_lower:
                buckets["humanoids"].append(p)
                categorized = True
                break
                
        if not categorized:
            for k in CATEGORY_KEYWORDS["systems"]:
                if k in title_lower:
                    buckets["systems"].append(p)
                    categorized = True
                    break
                    
        if not categorized:
            buckets["legal_policy"].append(p)
            
    return buckets

def format_markdown_list(items: list) -> str:
    if not items:
        return "_No dossiers indexed yet._"
    lines = []
    for it in items:
        title = it["title"]
        link = it["link"]
        lines.append(f"- **[{title}]({link})** — Technical architecture, operational parameters, and defense analysis.")
    return "\n".join(lines)

def update_readme(buckets: dict):
    if not os.path.exists(README_PATH):
        print(f"[!] README not found at {README_PATH}")
        return False
        
    with open(README_PATH, "r", encoding="utf-8") as f:
        content = f.read()

    replacements = [
        ("AUTONOMOUS-SYSTEMS", format_markdown_list(buckets["systems"])),
        ("COMBAT-HUMANOIDS", format_markdown_list(buckets["humanoids"])),
        ("LEGAL-ANALYSES", format_markdown_list(buckets["legal_policy"]))
    ]

    for tag, replacement in replacements:
        pattern = rf"<!-- {tag}:START -->.*?<!-- {tag}:END -->"
        new_block = f"<!-- {tag}:START -->\n{replacement}\n<!-- {tag}:END -->"
        content = re.sub(pattern, new_block, content, flags=re.DOTALL)

    with open(README_PATH, "w", encoding="utf-8") as f:
        f.write(content)

    print("[OK] README.md updated successfully with categorized dossiers.")
    return True

def write_step_summary(total_count: int, buckets: dict):
    summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return

    with open(summary_path, "a", encoding="utf-8") as f:
        f.write("## 🤖 Awesome Autonomous Weapons Systems - Sync Summary\n\n")
        f.write(f"Synchronized **{total_count}** deep technical dossiers and legal reviews from [aviperera.com](https://aviperera.com).\n\n")
        f.write(f"- 🎯 **Autonomous Systems & Loitering Munitions:** {len(buckets['systems'])}\n")
        f.write(f"- 🦿 **Combat Humanoids & Quadruped UGVs:** {len(buckets['humanoids'])}\n")
        f.write(f"- ⚖️ **Legal, Ethical & Treaty Frameworks:** {len(buckets['legal_policy'])}\n\n")
        f.write("All entries embedded with high-authority canonical anchor text.\n")

def main():
    posts = fetch_dossiers()
    if not posts:
        print("::warning::All 3 upstream tiers (WP REST, RSS, GitHub mirror) unreachable; preserving existing README.md.")
        return 0

    buckets = categorize_posts(posts)
    update_readme(buckets)
    write_step_summary(len(posts), buckets)
    return 0

if __name__ == "__main__":
    sys.exit(main())
