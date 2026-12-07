# OFELIA Image Collector

A cloud-ready Python image collection pipeline for biodiversity research, computer vision, and machine learning datasets.

The collector retrieves species images and their associated provenance, attribution, and licensing metadata from official APIs:

- GBIF
- iNaturalist
- Wikimedia Commons

It supports both local filesystem storage and Google Cloud Storage (GCS), allowing execution on local machines, Google Colab, and cloud-based Python environments.

## Features

- Multi-provider image collection
- Local and Google Cloud Storage backends
- Application Default Credentials (ADC) authentication
- Image validation using Pillow
- SHA-256 content-based duplicate detection
- Provider-specific image ID deduplication
- Species- and provider-specific collection targets
- Resume collection using existing metadata
- Persistent per-image JSON metadata in GCS
- CSV-based metadata index
- Automatic metadata recovery after interrupted execution
- Asynchronous CSV checkpoints
- Image-level license filtering
- Timestamped console logging
- HTTP retry handling and request pacing
- Human review workflow through metadata status fields

## Architecture

```text
GBIF ────────────────┐
iNaturalist ─────────┼── Image Collector
Wikimedia Commons ───┘         │
                               ▼
                       Image Validation
                               │
                       SHA256 Deduplication
                               │
                       Metadata Processing
                               │
                  ┌────────────┴────────────┐
                  ▼                         ▼
             LocalStorage              GCSStorage
                  │                         │
             Images + CSV          Images + JSON
                                            │
                                   Async CSV Index
```

The storage backend is automatically selected based on the output path.

## Installation

### macOS / Linux

Requirements: Python 3.10 or later.

```bash
git clone https://github.com/CAG12/ofelia-imagecollector.git

cd ofelia-imagecollector

python3 -m venv .venv

source .venv/bin/activate

pip install -r requirements.txt
```

### Google Colab

```python
!git clone https://github.com/CAG12/ofelia-imagecollector.git

%cd /content/ofelia-imagecollector

%pip install -r requirements.txt
```

## Dependencies

```text
httpx>=0.27,<1
Pillow>=10,<13
google-cloud-storage
```

## Usage

### Local storage

```bash
python -u collector.py \
    --species species_306.csv \
    --out data \
    --limit-per-source 100 \
    --contact your-real-email@example.com
```

### Google Cloud Storage

```bash
python -u collector.py \
    --project your-google-cloud-project \
    --species species_306.csv \
    --out gs://your-bucket/raw \
    --limit-per-source 100 \
    --contact your-real-email@example.com
```

The destination bucket must already exist.

The collector automatically creates the required object prefixes.

### Command-line arguments

| Argument | Description | Default |
|---|---|---|
| `--species` | Input species CSV file | `species_306.csv` |
| `--out` | Local directory or GCS URI | `data` |
| `--project` | Google Cloud project ID | ADC/default project |
| `--limit-per-source` | Target number of stored images per species and provider | `3` |
| `--contact` | Real email address or website URL | Required |

The supported collection limit is between 1 and 100.

The contact value is included in a meaningful HTTP User-Agent. Use your own contact information, as it is visible to the external services you query.

## Google Cloud Authentication

The collector uses Google Application Default Credentials (ADC).

No credentials, passwords, API keys, or service account keys need to be embedded in the source code.

### Google Colab notebook

```python
from google.colab import auth

auth.authenticate_user()
```

The collector can then be executed from a notebook cell:

```python
!python -u collector.py \
    --project your-google-cloud-project \
    --species species_306.csv \
    --out gs://your-bucket/raw \
    --limit-per-source 100 \
    --contact your-real-email@example.com
```

### Google Colab terminal

```bash
gcloud auth application-default login --no-launch-browser

gcloud config set project YOUR_PROJECT_ID

gcloud auth application-default set-quota-project YOUR_PROJECT_ID
```

### Local development

```bash
gcloud auth application-default login

gcloud config set project YOUR_PROJECT_ID

gcloud auth application-default set-quota-project YOUR_PROJECT_ID
```

### Google Cloud environments

For supported managed execution environments, use an attached service account with the appropriate IAM permissions.

The collector requires permission to:

- Read bucket metadata
- List and read objects
- Create image and metadata objects
- Replace the consolidated CSV index

Credentials must never be committed to the repository.

## Input Dataset

The input CSV contains species information.

The collector requires the following columns:

```csv
species,hungarian_name
Amanita_muscaria,Légyölő galóca
Boletus_edulis,Ízletes vargánya
Cantharellus_cibarius,Sárga rókagomba
```

Additional columns are permitted and ignored by the collector.

Scientific names are derived from species identifiers by replacing underscores with spaces.

## Storage Structure

### Local filesystem

```text
data/
├── images.csv
├── Amanita_muscaria/
│   ├── inaturalist_....jpg
│   ├── gbif_....jpg
│   └── wikimedia_....jpg
├── Boletus_edulis/
└── Cantharellus_cibarius/
```

### Google Cloud Storage

```text
gs://your-bucket/
└── raw/
    ├── images/
    │   ├── Amanita_muscaria/
    │   ├── Boletus_edulis/
    │   └── Cantharellus_cibarius/
    └── metadata/
        ├── images.csv
        └── records/
            ├── inaturalist_....json
            ├── gbif_....json
            └── wikimedia_....json
```

Images are uploaded directly from memory to GCS.

No permanent local image storage is required when using the GCS backend.

## Collection Limits

The collector tracks the number of existing images for each species and provider.

For example, with:

```bash
--limit-per-source 100
```

| Species | Provider | Existing | Target | Remaining |
|---|---|---:|---:|---:|
| Amanita muscaria | iNaturalist | 50 | 100 | 50 |
| Amanita muscaria | GBIF | 80 | 100 | 20 |
| Amanita muscaria | Wikimedia | 100 | 100 | 0 |

Providers that have already reached the configured target are skipped.

Only successfully stored images increase the collection counter.

The target is not guaranteed to be reached. The current adapters retrieve a limited set of candidates without full pagination. Duplicate images, insufficient source results, invalid images, and license restrictions may reduce the actual number of collected images.

## Duplicate Detection

The collector implements two levels of duplicate detection:

### Image ID

A deterministic image identifier is generated using the provider name and provider-specific image identifier.

Previously collected image IDs are skipped before downloading the image again.

### SHA-256

Downloaded image bytes are hashed using SHA-256.

Byte-identical images are rejected, including duplicates originating from different providers.

Visually identical images with different encodings, resolutions, or compression settings are not necessarily detected.

Perceptual hashing is planned for a future release.

## Metadata Management

Each downloaded image is associated with structured metadata, including:

| Field | Description |
|---|---|
| `image_id` | Deterministic image identifier |
| `species_id` | OFELIA species identifier |
| `scientific_name` | Scientific species name |
| `provider` | Source provider |
| `provider_image_id` | Original provider identifier |
| `source_url` | Source page URL |
| `image_url` | Direct image URL |
| `author` | Photographer or author information |
| `attribution` | Attribution information |
| `license` | Image license |
| `license_version` | License version, if available |
| `license_url` | License reference URL |
| `license_checked_at` | License metadata retrieval date |
| `download_date` | Download date |
| `original_path` | Stored image location |
| `sha256` | SHA-256 content checksum |
| `modifications` | Local image modifications |
| `status` | Human review status |
| `license_raw` | Original provider license information |

All newly collected images receive:

```text
status = pending_review
```

## Asynchronous CSV Checkpoints

The GCS backend stores individual JSON metadata records immediately after successfully uploading an image.

The consolidated CSV index is periodically regenerated using a single background worker.

The current checkpoint interval is:

```python
CHECKPOINT_EVERY = 10
```

The background worker uploads a snapshot of the accumulated metadata while the main collector continues downloading images.

Only one CSV checkpoint worker is used to prevent concurrent checkpoint uploads from overwriting newer states with older ones.

During normal shutdown, the collector waits for the pending checkpoint and saves the final CSV state.

## Resume and Recovery

When the collector starts:

1. Download the existing `metadata/images.csv` index.
2. Build in-memory image ID and SHA-256 indexes.
3. List the individual JSON metadata objects.
4. Download only JSON records missing from the CSV index.
5. Calculate existing image counts per species and provider.
6. Resume collection.

Individual JSON records are the durable metadata source; the consolidated CSV provides a convenient index and export format.

This avoids downloading every JSON metadata object during each execution, although listing all metadata objects is still required for recovery.

The current implementation supports a single active collector per destination. Concurrent collector instances writing to the same CSV index are not supported.

## Logging

The collector uses Python's standard logging module with timestamped console output.

Example:

```text
19:30:01 INFO Image Collector started
19:30:02 INFO GCSStorage initialized
19:30:03 INFO Loaded 1250 records from CSV
19:30:04 INFO Recovered 3 records
19:30:05 INFO Species Amanita_muscaria
19:30:05 INFO inaturalist: existing=50, remaining=50
19:30:20 INFO Async CSV checkpoint scheduled: 1260 records
```

### Save logs to a file

```bash
python -u collector.py \
    --species species_306.csv \
    --out data \
    --limit-per-source 100 \
    --contact your-real-email@example.com \
    2>&1 | tee -a collector.log
```

### Monitor execution

```bash
tail -f collector.log
```

### Filter warnings and errors

```bash
grep -E "ERROR|WARNING" collector.log
```

Centralized Google Cloud Logging integration is planned for a future release.

## Performance and Resource Management

The collector currently implements:

- Persistent HTTP connections
- Conservative HTTP request pacing
- Retry handling for transient network failures and selected HTTP errors
- In-memory image validation
- A 20 MiB accepted image size limit
- Constant-time average membership checks using Python sets
- CSV-based metadata loading
- Asynchronous CSV checkpoint uploads

The current downloader buffers HTTP responses in memory before checking their size. The image size limit is therefore not a strict network or memory consumption limit.

Image downloads and individual GCS image uploads currently execute sequentially.

Future releases may introduce bounded producer-consumer queues, provider-specific rate limiting, concurrent downloads, streaming downloads, and asynchronous image uploads.

## Safety and Legal Considerations

- Never automatically publish records marked `pending_review`.
- Only explicitly recognized image-level CC0, CC BY, or CC BY-SA license metadata is accepted.
- License metadata retrieval does not replace independent verification of licensing rights.
- GBIF occurrence licenses are not equivalent to media licenses. The collector evaluates the media license.
- iNaturalist photo metadata may not provide the exact license version. CC BY and CC BY-SA versions require manual verification.
- Wikimedia Commons metadata may be incomplete, incorrect, or ambiguous for multi-license images.
- Species identification must be independently validated.
- The Wikimedia adapter only retrieves files directly within the relevant species category.
- Some GBIF media are excluded because they do not provide HTTPS URLs or recognized media licenses.
- Source-provided size-reduced image variants may be downloaded. The collector does not locally resize or re-encode images.
- Always respect provider API limits, usage policies, attribution requirements, and applicable copyright law.
- No anti-bot bypass mechanisms are implemented.
- For high-volume collection, prefer official bulk datasets and download services.
- License evidence snapshots should be implemented before production-scale publication.

The software license does not grant rights to the images retrieved by the collector. Downloaded images remain subject to their original licenses and applicable terms.

## Cloud-Native Roadmap

### Phase 1 — Core infrastructure

- [x] Local storage backend
- [x] Google Cloud Storage backend
- [x] Google Colab support
- [x] ADC authentication
- [x] SHA-256 deduplication
- [x] CSV metadata index
- [x] Persistent JSON metadata
- [x] Asynchronous CSV checkpoints
- [x] Metadata recovery
- [x] Species- and provider-specific collection counters

### Phase 2 — Performance and scalability

- [ ] Full API pagination
- [ ] Provider-specific rate limiting
- [ ] Concurrent image downloads
- [ ] Asynchronous GCS image uploads
- [ ] Producer-consumer architecture
- [ ] Streaming image downloads
- [ ] Bulk metadata storage
- [ ] SQLite or cloud-native ingestion state
- [ ] Multiple collector workers
- [ ] Official bulk dataset adapters

### Phase 3 — Data engineering and MLOps

- [ ] Google Cloud Logging integration
- [ ] Google Cloud Monitoring metrics
- [ ] Google Cloud Run Jobs deployment
- [ ] Apache Beam / Dataflow integration
- [ ] BigQuery metadata integration
- [ ] Parquet and TFRecord dataset generation
- [ ] Vertex AI training integration
- [ ] Versioned training datasets

### Phase 4 — Image intelligence

- [ ] Taxon ID mapping
- [ ] Image quality analysis
- [ ] Perceptual hash duplicate detection
- [ ] Image embeddings
- [ ] Automated species classification
- [ ] Human approval interface
- [ ] License evidence snapshots
- [ ] Attribution export
- [ ] WebP derivatives
- [ ] Dataset packaging and versioned manifests

## Tests

```bash
python -m unittest discover -s tests -v
```

The original unit tests use local fake API responses.

The current release should be validated against a small sample before large-scale execution. Full integration testing of the GCS backend, interrupted execution recovery, and asynchronous checkpoints remains necessary.

## License

See the `LICENSE` file for software licensing terms.

## Project

OFELIA — Biodiversity Intelligence and Computer Vision

Developed by István Benedek.

Website: https://ibenedek.com

Repository: https://github.com/CAG12/ofelia-imagecollector
