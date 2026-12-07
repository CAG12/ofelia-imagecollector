#!/usr/bin/env python3
"""OFELIA legal-first species image collector (small batch MVP).

Metadata from official APIs. Every downloaded item stays PENDING_REVIEW until
an editor validates identity, attribution and license evidence.
"""


from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx
from PIL import Image, UnidentifiedImageError

LOGGER = logging.getLogger("ofelia")


FIELDS = [
    "image_id", 
    "species_id", 
    "scientific_name", 
    "provider", 
    "provider_image_id",
    "source_url", 
    "image_url", 
    "author", 
    "attribution", 
    "license",
    "license_version", 
    "license_url", 
    "license_checked_at", 
    "download_date",
    "original_path", 
    "sha256", 
    "modifications", 
    "status", 
    "license_raw",
]



MAX_IMAGE_BYTES = 20 * 1024 * 1024

ACCEPTED = {"CC0", "CC BY", "CC BY-SA"}


def clean_html(value: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", value or "")).split())


def utc_date() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def license_from_url(url: str) -> tuple[str, str, str] | None:
    """Accept ONLY explicitly recognized CC URLs, not 'public domain' guesses."""
    url = html.unescape(str(url or "")).strip()
    parsed = urlparse(url)
    if parsed.hostname not in ("creativecommons.org", "www.creativecommons.org"):
        return None
    parts = parsed.path.strip("/").split("/")
    if parts[:3] == ["publicdomain", "zero", "1.0"]:
        return "CC0", "1.0", "https://creativecommons.org/publicdomain/zero/1.0/"
    if len(parts) >= 3 and parts[0] == "licenses" and parts[1] in ("by", "by-sa"):
        ver = parts[2]
        if re.fullmatch(r"[1-4](?:\.0|\.5)?", ver):
            lic = "CC BY" if parts[1] == "by" else "CC BY-SA"
            return lic, ver, f"https://creativecommons.org/licenses/{parts[1]}/{ver}/"
    return None


def license_from_code(code: str) -> tuple[str, str, str] | None:
    """iNat only provides license code, not necessarily an individual license URL/version."""
    mapping = {"cc0": "CC0", "cc-by": "CC BY", "cc-by-sa": "CC BY-SA"}
    value = mapping.get((code or "").strip().lower())
    if not value:
        return None
    if value == "CC0":
        return value, "1.0", "https://creativecommons.org/publicdomain/zero/1.0/"
    return value, "", ""  # Version must be verified from the source page.


@dataclass
class Candidate:
    species_id: str
    scientific_name: str
    provider: str
    provider_image_id: str
    source_url: str
    image_url: str
    author: str
    attribution: str
    license: str
    license_version: str
    license_url: str
    license_raw: str

    @property
    def image_id(self) -> str:
        digest = hashlib.sha256(f"{self.provider}:{self.provider_image_id}".encode()).hexdigest()[:16]
        return f"{self.provider}_{digest}"


class Client:
    def __init__(self, contact: str):
        user_agent = f"OFELIA ImageCollector/0.1 ({contact}) python-httpx"
        self.client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=httpx.Timeout(30.0, connect=15.0),
            follow_redirects=True,
        )
        self.last_request = 0.0

    def close(self):
        self.client.close()

    def request(self, url: str, *, params: dict | None = None) -> httpx.Response:
        # Conservative global pacing, suitable for low-volume API use.
        elapsed = time.monotonic() - self.last_request
        if elapsed < 1.1:
            time.sleep(1.1 - elapsed)
        for attempt in range(4):
            self.last_request = time.monotonic()
            try:
                result = self.client.get(url, params=params)
                if result.status_code in (429, 500, 502, 503, 504):
                    retry_after = result.headers.get("Retry-After", "")
                    delay = float(retry_after) if retry_after.isdigit() else min(2 ** attempt, 16)
                    if attempt == 3:
                        result.raise_for_status()
                    LOGGER.warning("HTTP %s: retry in %.1fs", result.status_code, delay)
                    time.sleep(delay)
                    continue
                result.raise_for_status()
                return result
            except (httpx.ConnectError, httpx.ReadTimeout) as exc:
                if attempt == 3:
                    raise
                LOGGER.warning("Request failure (%s), retrying", exc)
                time.sleep(2 ** attempt)
        raise RuntimeError("HTTP retry limit reached")

    def json(self, url: str, **params) -> dict:
        return self.request(url, params=params).json()


def inat_candidates(client: Client, species_id: str, limit: int):
    name = species_id.replace("_", " ")
    data = client.json(
        "https://api.inaturalist.org/v1/observations",
        taxon_name=name, quality_grade="research", photos="true",
        photo_license="cc0,cc-by,cc-by-sa", per_page=min(100, max(20, limit * 5)), page=1,
    )
    n = 0
    for obs in data.get("results", []):
        taxon = obs.get("taxon") or {}
        # Don't quietly assign subspecies, synonyms or related taxa to the species.
        if (taxon.get("name") or "").casefold() != name.casefold():
            continue
        for photo in obs.get("photos") or []:
            lic = license_from_code(photo.get("license_code"))
            if not lic or not photo.get("id") or not photo.get("url"):
                continue
            photo_url = photo["url"]
            # Official iNaturalist API docs permit changing the size component.
            image_url = re.sub(r"/(square|thumb|small|medium|large)\.", "/large.", photo_url)
            attr = clean_html(photo.get("attribution", ""))
            # Exact photographer is not reliably in the observation's user object.
            author = attr
            yield Candidate(species_id, name, "inaturalist", str(photo["id"]),
                f"https://www.inaturalist.org/photos/{photo['id']}", image_url,
                author, attr, *lic, photo.get("license_code", ""))
            n += 1
            if n >= limit:
                return


def gbif_candidates(client: Client, species_id: str, limit: int):
    name = species_id.replace("_", " ")
    match = client.json("https://api.gbif.org/v1/species/match", name=name)
    if match.get("rank") != "SPECIES" or match.get("matchType") == "NONE" or match.get("confidence", 0) < 90:
        LOGGER.warning("GBIF taxonomy match requires review: %s => %s", name, match)
        return
    taxon_key = match.get("usageKey")
    if not taxon_key:
        return
    data = client.json(
        "https://api.gbif.org/v1/occurrence/search",
        taxon_key=taxon_key, media_type="StillImage", limit=min(300, max(limit * 10, 30)), offset=0,
    )
    n = 0
    for occurrence in data.get("results", []):
        # Keep only exact-species records, rather than descendant/related taxa.
        if (occurrence.get("species") or "").casefold() != name.casefold():
            continue
        for i, media in enumerate(occurrence.get("media", [])):
            direct_url = media.get("identifier", "")
            lic = license_from_url(media.get("license", ""))
            if not lic or not direct_url.lower().startswith("https://"):
                continue
            if "image" not in (media.get("format") or "image/").lower():
                continue
            author = clean_html(media.get("creator") or media.get("rightsHolder") or "")
            yield Candidate(species_id, name, "gbif", f"{occurrence['key']}:{i}",
                f"https://www.gbif.org/occurrence/{occurrence['key']}", direct_url,
                author, author, *lic, media.get("license", ""))
            n += 1
            if n >= limit:
                return


def wikipedia_candidates(client: Client, species_id: str, limit: int):
    name = species_id.replace("_", " ")
    # Discover files *directly* in the taxon's Commons category; no broad search.
    data = client.json(
        "https://commons.wikimedia.org/w/api.php",
        action="query", format="json", generator="categorymembers",
        gcmtitle=f"Category:{name}", gcmtype="file", gcmlimit=min(50, max(limit * 3, 10)),
        prop="imageinfo", iiprop="url|extmetadata", iiurlwidth=1600,
    )
    n = 0
    for page in (data.get("query") or {}).get("pages", {}).values():
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        def m(k):
            return (meta.get(k) or {}).get("value", "")
        lic = license_from_url(m("LicenseUrl"))
        if not lic or clean_html(m("NonFree")).lower() == "true":
            continue
        author = clean_html(m("Artist") or m("Attribution"))
        attribution = clean_html(m("Attribution") or m("Artist"))
        image_url = info.get("thumburl") or info.get("url")
        title = page.get("title", "")
        if not image_url or not title:
            continue
        yield Candidate(species_id, name, "wikimedia", title,
            "https://commons.wikimedia.org/wiki/" + title.replace(" ", "_"),
            image_url, author, attribution, *lic, m("LicenseUrl"))
        n += 1
        if n >= limit:
            return


def read_species(path: Path):
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            species_id = row.get("species", "").strip()
            name = row.get("hungarian_name", "").strip()
            if species_id and name:
                yield species_id, name


def save_candidate(client: Client, candidate: Candidate, output: Path, hashes: set[str]) -> dict | None:
    """Download and verify image. Never modify photo pixels in this stage."""
    try:
        response = client.request(candidate.image_url)
        length = int(response.headers.get("content-length", "0") or "0")
        if length > MAX_IMAGE_BYTES or len(response.content) > MAX_IMAGE_BYTES:
            LOGGER.info("Skipping >20MB %s", candidate.source_url)
            return None
        raw = response.content
        with Image.open(io.BytesIO(raw)) as picture:
            picture.verify()
        with Image.open(io.BytesIO(raw)) as picture:
            fmt = picture.format
        suffix = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "TIFF": "tif"}.get(fmt)
        if not suffix:
            LOGGER.info("Unsupported image type for %s: %s", candidate.source_url, fmt)
            return None
        digest = hashlib.sha256(raw).hexdigest()
        if digest in hashes:
            LOGGER.info("Duplicate bytes: %s", candidate.source_url)
            return None
        #relative = Path("originals") / candidate.provider / f"{candidate.image_id}.{suffix}"
        relative = Path(candidate.species_id) / f"{candidate.image_id}.{suffix}"
        destination = output / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
        hashes.add(digest)
        # 'pending_review' means not publishable until a human verifies rights and taxon.
        return {
            "image_id": candidate.image_id,
            "species_id": candidate.species_id,
            "scientific_name": candidate.scientific_name,
            "provider": candidate.provider,
            "provider_image_id": candidate.provider_image_id,
            "source_url": candidate.source_url,
            "image_url": candidate.image_url,
            "author": candidate.author,
            "attribution": candidate.attribution,
            "license": candidate.license,
            "license_version": candidate.license_version,
            "license_url": candidate.license_url,
            "license_checked_at": utc_date(),
            "download_date": utc_date(),
            "original_path": str(relative),
            "sha256": digest,
            "modifications": "none",
            "status": "pending_review",
            "license_raw": candidate.license_raw,
        }
    except (httpx.HTTPError, OSError, ValueError, UnidentifiedImageError) as e:
        LOGGER.warning("Download skipped: %s (%s)", candidate.source_url, e)
        return None


def main():
    parser = argparse.ArgumentParser(description="OFELIA image collector MVP")
    parser.add_argument("--species", type=Path, default=Path("species_306.csv"))
    parser.add_argument("--out", type=Path, default=Path("data"))
    parser.add_argument("--contact", required=True, help="Real email or website URL for Wikimedia-compliant User-Agent")
    parser.add_argument("--limit-per-source", type=int, default=3)
    args = parser.parse_args()
    if not (1 <= args.limit_per_source <= 100):
        parser.error("--limit-per-source must be between 1 and 100 (small batch MVP)")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args.out.mkdir(parents=True, exist_ok=True)
    csv_path = args.out / "images.csv"
    old_rows = []
    if csv_path.exists():
        with csv_path.open(newline="", encoding="utf-8") as f:
            old_rows = list(csv.DictReader(f))
    known_ids = {r["image_id"] for r in old_rows}
    known_hashes = {r["sha256"] for r in old_rows}
    client = Client(args.contact)
    total = 0
    try:
        with csv_path.open("a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS)
            if not old_rows:
                writer.writeheader()
            for species_id, name in read_species(args.species):
                LOGGER.info("Species %s: %s", species_id, name)
                #adapters = [inat_candidates, gbif_candidates, wikipedia_candidates]
                adapters = [inat_candidates]
                for adapter in adapters:
                    try:
                        for cand in adapter(client, species_id, args.limit_per_source):
                            if cand.image_id in known_ids:
                                continue
                            if cand.license not in ACCEPTED:
                                continue
                            if cand.license != "CC0" and not (cand.author or cand.attribution):
                                LOGGER.info("Missing photographer credit: %s", cand.source_url)
                                continue
                            row = save_candidate(client, cand, args.out, known_hashes)
                            if row is not None:
                                writer.writerow(row)
                                f.flush()
                                known_ids.add(cand.image_id)
                                total += 1
                    except (httpx.HTTPError, ValueError, KeyError) as e:
                        LOGGER.warning("Source %s failed for %s: %s", adapter.__name__, name, e)
    finally:
        client.close()
    LOGGER.info("Added %s downloaded images to %s", total, csv_path)
    LOGGER.info("All items remain pending_review; do not publish without review.")


if __name__ == "__main__":
    main()
