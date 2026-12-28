from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import re
from urllib.parse import urlparse
import requests

SOURCES_DIR = Path("sources")
REMOTE_PLAYLISTS = {
    "Iraq / Arabic": [
        "https://github.io",
        "https://github.io",
    ],
    "Qatar / beIN": [
        "https://github.io",
    ],
    "Saudi Arabia": [
        "https://github.io",
    ],
    "Jordan": [
        "https://github.io",
    ],
}
EXCLUDED_HOST = "edge02.cdn.omxx.net"
OUTPUT_FILE = "sports_open.m3u"
TIMEOUT = 6
MAX_BACKUPS_PER_CHANNEL = 3

PRIORITY_GROUPS = [
    "Iraq / Arabic",
    "Qatar / beIN",
    "Saudi Arabia",
    "Jordan",
    "Turkey",
    "UK / English",
]

SPORTS_FILTER_REGEX = re.compile(
    r"\b(sport|sports|spor|bein|beinxtra|alkass|al\s*kass|ssc|riyadiyah|dazn|espn|sky\s*sport|tnt\s*sport|eurosport|setanta|arena\s*sport|digi\s*sport|match\s*tv|tsn|sportsnet|fox\s*sport|ziggo|sportitalia|on\s*time)\b|وەرزش|رياضة|الرياضية|سبورت|الكأس|كأس",
    re.IGNORECASE,
)

GROUP_RULES = [
    (
        r"\b(iraq|iraqi|arab|arabic|kurd|kurdistan|korek|rudaw|nrt|sharqiya|alrabiaa|ad\s*sport|dubai\s*sport|on\s*time)\b|عراق|عربي|العراق|كورد",
        "Iraq / Arabic",
    ),
    (
        r"\b(qatar|bein|beinxtra|alkass|al\s*kass)\b",
        "Qatar / beIN",
    ),
    (
        r"\b(saudi|ksa|ssc|riyadiyah)\b|(^|[_\-\s])sa([_\-\s]|$)",
        "Saudi Arabia",
    ),
    (
        r"\b(jordan|jordansport|urd)\b",
        "Jordan",
    ),
    (
        r"\b(turkey|turkish|trt\s*spor|trt\s*yildiz|s\s*sport|tivibu|aspor|a\s*spor|ht\s*spor)\b",
        "Turkey",
    ),
    (
        r"\b(uk|england|bbc|sky\s*sports|tnt\s*sports|premier\s*sports|itv\s*sport)\b",
        "UK / English",
    ),
    (
        r"\b(germany|german|dazn\s*de|magenta|sport1|sky\s*sport\s*de)\b|(^|[_\-\s])de([_\-\s]|$)",
        "Germany",
    ),
    (
        r"\b(france|french|canal\+|rmc\s*sport|lequipe)\b|(^|[_\-\s])fr([_\-\s]|$)",
        "France",
    ),
    (
        r"\b(italy|italian|rai\s*sport|sportitalia|sportoutdoor|samsungitaly)\b",
        "Italy",
    ),
    (
        r"\b(canada|tsn|sportsnet)\b|(^|[_\-\s])ca([_\-\s]|$)",
        "Canada",
    ),
    (
        r"\b(australia|fox\s*sports\s*au|kayo)\b|(^|[_\-\s])au([_\-\s]|$)",
        "Australia",
    ),
    (
        r"\b(brazil|sportv|premiere|band\s*sports)\b|(^|[_\-\s])br([_\-\s]|$)",
        "Brazil",
    ),
    (
        r"\b(russia|russian|match\s*tv|matchtv)\b|матч",
        "Russia",
    ),
    (
        r"\b(denmark|danish|tv2\s*sport|viaplay\s*dk)\b",
        "Denmark",
    ),
    (
        r"\b(sweden|swedish|tv4|svt)\b",
        "Sweden",
    ),
    (
        r"\b(czech|czechia|o2\s*tv|nova\s*sport)\b",
        "Czechia",
    ),
    (
        r"\b(romania|romanian|digi\s*sport|prima\s*sport)\b",
        "Romania",
    ),
    (
        r"\b(serbia|serbian|arena\s*sport)\b",
        "Serbia",
    ),
    (
        r"\b(china|chinese|cctv|migu)\b",
        "China",
    ),
    (
        r"\b(netherlands|dutch|ziggo|espn\s*nl)\b",
        "Netherlands",
    ),
    (
        r"\b(setanta)\b",
        "Setanta Sports",
    ),
]
def group_sort_key(group: str) -> tuple[int, str]:
    if group in PRIORITY_GROUPS:
        return (PRIORITY_GROUPS.index(group), group.lower())
    if group == "International Sports":
        return (len(PRIORITY_GROUPS) + 2, group.lower())
    return (len(PRIORITY_GROUPS) + 1, group.lower())


def quality_rank(extinf: str, url: str) -> int:
    text = f"{extinf} {url}".lower()
    if re.search(r"\b(4k|uhd|2160p?)\b", text):
        return 0
    if re.search(r"\b(fhd|full\s*hd|1080p?)\b", text):
        return 1
    if re.search(r"\b(hd|720p?)\b", text):
        return 2
    if re.search(r"\b(sd|480p?|360p?)\b", text):
        return 4
    return 3


def is_excluded_host(host: str) -> bool:
    host = (host or "").lower()
    return host == EXCLUDED_HOST or host.endswith("." + EXCLUDED_HOST)


def is_valid_url(url: str) -> bool:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        return False
    if is_excluded_host(parsed.hostname or ""):
        return False
    return parsed.path.lower().endswith(".m3u8")


def extract_channel_name(extinf: str) -> str:
    if "," in extinf:
        return extinf.rsplit(",", 1)[1].strip()
    return extinf.strip()


def normalize_channel_key(name: str) -> str:
    cleaned = re.sub(r"\s*[\(\[].*?[\)\]]", "", name.lower())
    cleaned = re.sub(r"\b(hd|fhd|uhd|4k|sd|720p|1080p|2160p)\b", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or name.lower().strip()


def detect_group(
    extinf: str, url: str, source_stem: str, forced_group: str | None = None
) -> str:
    if forced_group:
        return forced_group
    channel_name = extract_channel_name(extinf)
    haystack = f"{source_stem} {channel_name} {url}".lower()
    for pattern, label in GROUP_RULES:
        if re.search(pattern, haystack, flags=re.IGNORECASE):
            return label
    return "International Sports"


def set_group_title(extinf: str, group: str) -> str:
    safe_group = group.replace('"', "'")
    if "," not in extinf:
        return f'#EXTINF:-1 group-title="{safe_group}",{extinf.strip()}'
    meta, name = extinf.rsplit(",", 1)
    if re.search(r'group-title="[^"]*"', meta, flags=re.IGNORECASE):
        meta = re.sub(
            r'group-title="[^"]*"',
            f'group-title="{safe_group}"',
            meta,
            flags=re.IGNORECASE,
        )
    else:
        meta = f'{meta.strip()} group-title="{safe_group}"'
    return f"{meta},{name.strip()}"


def with_backup_label(extinf: str, backup_index: int) -> str:
    if "," not in extinf:
        return f"{extinf} [Backup {backup_index}]"
    meta, name = extinf.rsplit(",", 1)
    return f"{meta},{name.strip()} [Backup {backup_index}]"


def parse_file_entries(
    text: str,
    source_stem: str,
    forced_group: str | None = None,
    require_sports_match: bool = False,
) -> list[tuple[str, str]]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    entries = []
    current_extinf = None
    url_pattern = re.compile(r"https?://\S+", re.IGNORECASE)

    for idx, line in enumerate(lines, start=1):
        if line.startswith("#EXTINF"):
            current_extinf = line
            continue
        if line.startswith("#"):
            continue

        match = url_pattern.search(line)
        if not match:
            continue

        url = match.group(0).rstrip(",;")
        if not is_valid_url(url):
            current_extinf = None
            continue

        if current_extinf:
            raw_extinf = current_extinf
            current_extinf = None
        else:
            prefix = line[: match.start()].strip(" ,:-|\t")
            name = prefix if prefix else f"{source_stem} {idx}"
            raw_extinf = f"#EXTINF:-1,{name}"

        if require_sports_match and not SPORTS_FILTER_REGEX.search(f"{raw_extinf} {url}"):
            continue

        group = detect_group(raw_extinf, url, source_stem, forced_group=forced_group)
        entries.append((set_group_title(raw_extinf, group), url))

    return entries


def check_stream(entry: tuple[str, str]) -> tuple[str, str] | None:
    extinf, url = entry
    try:
        with requests.get(
            url,
            timeout=TIMEOUT,
            stream=True,
            allow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0"},
        ) as r:
            if r.status_code != 200:
                return None
            final_url = r.url
            if is_excluded_host(urlparse(final_url).hostname or ""):
                return None
            first_chunk = next(r.iter_content(chunk_size=128), b"")
            if b"#EXTM3U" in first_chunk:
                chosen = (
                    final_url
                    if urlparse(final_url).path.lower().endswith(".m3u8")
                    else url
                )
                return (extinf, chosen)
    except requests.RequestException:
        return None
    return None


def main() -> None:
    seen_urls = set()
    candidates = []

    if SOURCES_DIR.exists():
        for file_path in sorted(SOURCES_DIR.rglob("*")):
            if not file_path.is_file():
                continue
            if file_path.suffix.lower() not in (".txt", ".m3u", ".m3u8"):
                continue
            text = file_path.read_text(encoding="utf-8", errors="ignore")
            for extinf, url in parse_file_entries(text, file_path.stem):
                if url not in seen_urls:
                    seen_urls.add(url)
                    candidates.append((extinf, url))

    for group_name, urls in REMOTE_PLAYLISTS.items():
        for remote_url in urls:
            try:
                resp = requests.get(
                    remote_url,
                    timeout=20,
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                resp.raise_for_status()
                resp.encoding = resp.apparent_encoding or "utf-8"
            except requests.RequestException as err:
                print(f"Skipped remote {remote_url}: {err}")
                continue

            for extinf, url in parse_file_entries(
                resp.text,
                group_name,
                forced_group=group_name,
                require_sports_match=True,
            ):
                if url not in seen_urls:
                    seen_urls.add(url)
                    candidates.append((extinf, url))

    grouped: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    seen_final_urls = set()

    with ThreadPoolExecutor(max_workers=20) as pool:
        futures = [pool.submit(check_stream, item) for item in candidates]
        for fut in as_completed(futures):
            result = fut.result()
            if not result:
                continue
            extinf, final_url = result
            if final_url in seen_final_urls:
                continue
            seen_final_urls.add(final_url)
            match = re.search(r'group-title="([^"]*)"', extinf)
            group = match.group(1) if match else "International Sports"
            key = (group, normalize_channel_key(extract_channel_name(extinf)))
            grouped[key].append((extinf, final_url))

    output_entries = []
    for key in sorted(
        grouped.keys(), key=lambda item: (group_sort_key(item[0]), item[1])
    ):
        streams = sorted(
            grouped[key],
            key=lambda item: quality_rank(item[0], item[1]),
        )[: 1 + MAX_BACKUPS_PER_CHANNEL]
        primary_extinf, primary_url = streams[0]
        output_entries.append((primary_extinf, primary_url))
        for idx, (backup_extinf, backup_url) in enumerate(streams[1:], start=1):
            output_entries.append((with_backup_label(backup_extinf, idx), backup_url))

    temp_file = OUTPUT_FILE + ".tmp"
    with open(temp_file, "w", encoding="utf-8") as f:
        f.write("#EXTM3U\n")
        for extinf, url in output_entries:
            f.write(f"{extinf}\n{url}\n")
    os.replace(temp_file, OUTPUT_FILE)

    print(
        f"Saved {len(output_entries)} working streams across {len(grouped)} channels to {OUTPUT_FILE}"
    )


if __name__ == "__main__":
    main()
