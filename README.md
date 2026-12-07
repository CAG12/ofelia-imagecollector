# OFELIA Image Collector — MVP

Prototype Python pipeline for small batches of images from official APIs:
* GBIF,
* iNaturalist and
* Wikimedia Commons.


It downloads selected images and appends their provenance and copyright fields to `data/images.csv`.

## Install (macOS / Linux)

```bash
cd ofelia-imagecollector
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Edit `species.csv` (one OFELIA species per line).

```bash
python collector.py \
  --species species.csv \
  --out data \
  --limit-per-source 3 \
  --contact your-real-email@example.com
```

The `--contact` value is used in a meaningful User-Agent (required by Wikimedia).
Use your own contact address; it is visible to the sites you query.

## Files

- `species.csv`: `species_id,scientific_name`.
- `data/images.csv`: one row per *downloaded original/derived-source image*.
- `data/originals/{provider}/...`: bytes downloaded from the source. The image
  may be a **size-reduced version provided by the external API**; no local
  modifications are made by the collector.

## Safety / legal notes

- **Never automatically publish** `status=pending_review` records.
- Verifiable image-level CC0, CC BY or CC BY-SA only.
- GBIF occurrence license != media license, so this code only reads media.license.
- iNaturalist photos have `license_code`, but license version is not exposed
  here, so BY / BY-SA versions remain blank for manual source-page verification.
- Commons extmetadata may be incomplete, wrong or ambiguous for multi-license
  images; also verify taxon identification and source terms manually.
- GBIF records from iNaturalist may duplicate iNaturalist records; SHA256
  removes byte-identical images, but perceptual hash and source-ID deduplication
  are a later step.
- The Commons adapter only reads files directly within a species category;
  this is deliberately conservative and may miss photos.
- This is a **small batch** collector. For high-volume use, use iNaturalist's
  licensed observation image dataset, GBIF download services and Commons batch
  facilities, with their respective conditions.
- HTTPS media links only; some GBIF media are excluded.
- The downloader currently buffers images in RAM with a 20 MiB cap and limits
  requests to approximately one request per second. No anti-bot bypass.
- For accurate attribution store source metadata *and* a license evidence
  snapshot in the next production iteration.
- CSV alone is not a scalable job queue; use SQLite to track collection state
  before scaling to 5,000 species.

## Next phases

1. Taxon ID mapping (`gbif_taxon_key`, `inat_taxon_id`, `wikidata_qid`).
2. SQLite ingestion state, retries, progress, rate control per provider.
3. Image quality analysis + pHash duplicate detection.
4. Human approval UI to validate license and species identification.
5. WebP variants, attribution export, ZIP packaging and versioned manifest.

## Tests

```bash
python -m unittest discover -s tests -v
```

Unit tests use local fake API responses. **Live calls against public APIs were
not run** as part of creating this starter project; verify responses on a
small sample before scaling up.
