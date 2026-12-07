#!/usr/bin/env python3
"""OFELIA legal-first species image collector (small batch MVP).

Metadata from official APIs. Every downloaded item stays PENDING_REVIEW until
an editor validates identity, attribution and license evidence.
"""
from __future__ import annotations

import sys
import argparse
import csv
import hashlib
import html
import io
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor
import httpx
from PIL import Image, UnidentifiedImageError
from collections import Counter

LOGGER = logging.getLogger("ofelia")
FIELDS = [
    "image_id", "species_id", "scientific_name", "provider", "provider_image_id",
    "source_url", "image_url", "author", "attribution", "license",
    "license_version", "license_url", "license_checked_at", "download_date",
    "original_path", "sha256", "modifications", "status", "license_raw",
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
        user_agent = f"OFELIAImageCollector/0.1 ({contact}) python-httpx"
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


def commons_candidates(client: Client, species_id: str, limit: int):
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


class LocalStorage:
    """Preserve the original local directory and CSV format."""

    def __init__(self, output: str):
        self.root = Path(output)
        self.root.mkdir(parents=True, exist_ok=True)
        self.csv_path = self.root / "images.csv"

    def load_rows(self) -> list[dict]:
        if not self.csv_path.exists():
            return []
        with self.csv_path.open(newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def save(self, relative: Path, raw: bytes, row: dict, content_type: str):
        destination = self.root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
        empty = not self.csv_path.exists() or self.csv_path.stat().st_size == 0
        with self.csv_path.open("a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS)
            if empty:
                writer.writeheader()
            writer.writerow(row)

    def finalize(self, rows: list[dict]):
        pass


class GCSStorage:
    """Single-writer storage backend with durable per-image metadata."""

    def __init__(self, uri: str, project: str | None = None):
        from google.cloud import storage
        from google.api_core.exceptions import PreconditionFailed

        parsed = urlparse(uri)
        if parsed.scheme != "gs" or not parsed.netloc or parsed.query or parsed.fragment:
            raise ValueError("Expected gs://bucket[/prefix]")
        self.client = storage.Client(project=project)
        self.bucket = self.client.bucket(parsed.netloc)
        self.prefix = parsed.path.strip("/")
        self.precondition_failed = PreconditionFailed
        # Fail early if the bucket is missing or the identity cannot list objects.
        self.bucket.reload()
        LOGGER.info("GCSStorage initialized")


    def key(self, relative: str) -> str:
        return "/".join(part for part in (self.prefix, relative) if part)

    def load_rows(self) -> list[dict]:
        from google.api_core.exceptions import NotFound
        csv_blob = self.bucket.blob(
            self.key("metadata/images.csv")
        )

        # Load the consolidated metadata index
        try:
            content = csv_blob.download_as_text(
                encoding="utf-8"
            )
            rows = list(csv.DictReader(io.StringIO(content)))

        except NotFound:
            rows = []

        known_ids = {row["image_id"] for row in rows}

        LOGGER.info("Loaded %s records from CSV", len(rows))

        # Recover records not yet included in the CSV
        recovered = 0

        for blob in self.client.list_blobs(
            self.bucket,
            prefix=self.key("metadata/records/")
        ):
            if not blob.name.endswith(".json"):
                continue

            image_id = Path(blob.name).stem

            if image_id in known_ids:
                continue

            row = json.loads(
                blob.download_as_text(encoding="utf-8")
            )

            rows.append(row)
            known_ids.add(row["image_id"])
            recovered += 1
            LOGGER.info("Recovered %s", blob.name)

        LOGGER.info("Recovered %s records", recovered)

        return rows

    def save(self, relative: Path, raw: bytes, row: dict, content_type: str):
        image_key = self.key(f"images/{relative.as_posix()}")
        blob = self.bucket.blob(image_key)
        blob.metadata = {"sha256": row["sha256"], "image_id": row["image_id"]}
        try:
            blob.upload_from_string(raw, content_type=content_type, if_generation_match=0)
        except self.precondition_failed:
            # A previous run may have uploaded the image but not its JSON record.
            blob.reload()
            if (blob.metadata or {}).get("sha256") != row["sha256"]:
                raise RuntimeError(f"Existing object has a different or unknown checksum: {image_key}")
        row["original_path"] = f"gs://{self.bucket.name}/{image_key}"
        record = self.bucket.blob(self.key(f"metadata/records/{row['image_id']}.json"))
        try:
            record.upload_from_string(
                json.dumps(row, ensure_ascii=False),
                content_type="application/json",
                if_generation_match=0,
            )
        except self.precondition_failed:
            existing = json.loads(record.download_as_text(encoding="utf-8"))
            if (existing["sha256"], existing["original_path"]) != (row["sha256"], row["original_path"]):
                raise RuntimeError(f"Conflicting metadata for {row['image_id']}")
            row.update(existing)

    def finalize(self, rows: list[dict]):
        # CSV is a convenience export; JSON records are the source of truth.
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
        blob = self.bucket.blob(self.key("metadata/images.csv"))
        blob.upload_from_string(buffer.getvalue().encode("utf-8"), content_type="text/csv; charset=utf-8")


def save_candidate(client: Client, candidate: Candidate, output: LocalStorage | GCSStorage, hashes: set[str]) -> dict | None:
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
        # 'pending_review' means not publishable until a human verifies rights and taxon.
        row = {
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

    content_type = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "tif": "image/tiff"}[suffix]
    # Storage errors must not be mistaken for rejected downloads.
    output.save(relative, raw, row, content_type)
    hashes.add(digest)
    return row


CHECKPOINT_EVERY = 10

def main():
    print("start")
    parser = argparse.ArgumentParser(description="OFELIA image collector MVP")
    parser.add_argument("--species", type=Path, default=Path("species_306.csv"))
    parser.add_argument("--out", default="data", help="Local folder or gs://bucket/prefix")
    parser.add_argument("--project", default=None, help="Google Cloud project ID (optional)")
    parser.add_argument("--contact", required=True, help="Real email or website URL for Wikimedia-compliant User-Agent")
    parser.add_argument("--limit-per-source", type=int, default=3)
    args = parser.parse_args()
    if not (1 <= args.limit_per_source <= 100):
        parser.error("--limit-per-source must be between 1 and 100 (small batch MVP)")

    
    logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout)
    ],
    force=True
    )

    LOGGER.setLevel(logging.INFO)
    LOGGER.info("Image Collector started")

    output = GCSStorage(args.out, args.project) if args.out.startswith("gs://") else LocalStorage(args.out)
    old_rows = output.load_rows()
    LOGGER.info("Loaded %s existing metadata records", len(old_rows))
    known_ids = {r["image_id"] for r in old_rows}
    known_hashes = {r["sha256"] for r in old_rows}
    client = Client(args.contact)
    total = 0
    executor = ThreadPoolExecutor(max_workers=1)
    save_future = None
    last_checkpoint = 0

    species_counts = Counter((row["species_id"], row["provider"]) for row in old_rows)
    
    adapters = {
    "inaturalist": inat_candidates,
    "gbif": gbif_candidates,
    "wikimedia": commons_candidates
    }

    try:
        for species_id, name in read_species(args.species):
            LOGGER.info("Species %s: %s", species_id, name)
            
            
            for provider, adapter in adapters.items():
                key = (species_id, provider)

                existing = species_counts[key]

                remaining = max(
                    0, args.limit_per_source - existing
                )

                LOGGER.info(
                    "%s: existing=%s, remaining=%s",
                    provider, existing, remaining
                )

                if remaining == 0:
                    continue
                try:
                    for cand in adapter(client, species_id, args.limit_per_source):
                        if cand.image_id in known_ids:
                            continue
                        if cand.license not in ACCEPTED:
                            continue
                        if cand.license != "CC0" and not (cand.author or cand.attribution):
                            LOGGER.info("Missing photographer credit: %s", cand.source_url)
                            continue
                        row = save_candidate(client, cand, output, known_hashes)
                        if row is not None:
                            old_rows.append(row)
                            known_ids.add(cand.image_id)
                            species_counts[key] += 1
                            total += 1
                            # Asynchronous CSV checkpoint
                            if isinstance(output, GCSStorage):
                                if total - last_checkpoint >= CHECKPOINT_EVERY:

                                    if save_future is None or save_future.done():

                                        if save_future is not None:
                                            save_future.result()

                                        save_future = executor.submit(
                                            output.finalize,
                                            old_rows.copy()
                                        )

                                        last_checkpoint = total

                                        LOGGER.info(
                                            "Async CSV checkpoint scheduled: %s records",
                                            len(old_rows)
                                        )
                            if species_counts[key] >= args.limit_per_source:
                                break
                except (httpx.HTTPError, ValueError, KeyError) as e:
                    LOGGER.warning("Source %s failed for %s: %s", adapter.__name__, name, e)
    finally:
        client.close()
        try:
              # Wait for the previous checkpoint
              if save_future is not None:
                  save_future.result()

              # Save the complete final state
              output.finalize(old_rows)

              LOGGER.info(
                  "Final CSV saved: %s records",
                  len(old_rows)
              )
        finally:
              executor.shutdown(wait=True)
    output.finalize(old_rows)
    LOGGER.info("Added %s downloaded images to %s", total, args.out)
    LOGGER.info("All items remain pending_review; do not publish without review.")


if __name__ == "__main__":
    main()
