from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import re
from urllib.parse import urlparse
import requests

SOURCES_DIR = Path("sources")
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

GROUP_RULES = [
    (("iraq", "arab", "عراق", "عربي", "العراق", "كورد", "kurd"), "Iraq / Arabic"),
    (("qatar", "bein", "alkass"), "Qatar / beIN"),
    (("saudi", "sa_", "ssc", "ksa"), "Saudi Arabia"),
    (("urd", "jordan"), "Jordan"),
    (("tur", "turkey", "trt", "s sport", "tivibu"), "Turkey"),
    (("eng", "uk", "bbc", "sky sports", "tnt sports", "premier sports"), "UK / English"),
    (("de_", "germany", "german", "dazn de", "magenta"), "Germany"),
    (("fr_", "france", "french", "canal+", "rmc", "lequipe"), "France"),
    (("italy", "italian", "rai sport", "sportitalia"), "Italy"),
    (("ca_", "canada", "tsn", "sportsnet"), "Canada"),
    (("au_", "australia", "fox sports au", "kayo"), "Australia"),
    (("br_", "brazil", "sportv", "premiere", "band sports"), "Brazil"),
    (("ru_", "rus", "match", "матч"), "Russia"),
    (("dan", "denmark", "tv2 sport", "viaplay dk"), "Denmark"),
    (("tv4", "sweden", "svt"), "Sweden"),
    (("ces", "czech", "o2 tv", "nova sport"), "Czechia"),
    (("ron", "romania", "digi sport", "prima"), "Romania"),
    (("srp", "serbia", "arena sport"), "Serbia"),
    (("zho", "china", "cctv", "migu"), "China"),
    (("ziggo", "netherlands", "espn nl"), "Netherlands"),
    (("setanta",), "Setanta Sports"),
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


def detect_group(extinf: str, source_stem: str) -> str:
    channel_name = extract_channel_name(extinf)
    haystack = f"{source_stem} {channel_name}".lower()
    for keywords, label in GROUP_RULES:
        if any(word in haystack for word in keywords):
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


def parse_file_entries(text: str, source_stem: str) -> list[tuple[str, str]]:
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

        group = detect_group(raw_extinf, source_stem)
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
        for file_path in sorted(SOURCES_DIR.iterdir()):
            if file_path.suffix.lower() not in (".txt", ".m3u", ".m3u8"):
                continue
            text = file_path.read_text(encoding="utf-8", errors="ignore")
            for extinf, url in parse_file_entries(text, file_path.stem):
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
