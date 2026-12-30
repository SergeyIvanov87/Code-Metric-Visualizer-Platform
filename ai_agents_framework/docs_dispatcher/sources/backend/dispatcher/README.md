# Dispatcher backend composition

Each `Backend` aggregates an `AccessRecordEntryInterface` and a
`StorageRecordEntryInterface`. The access implementation owns index I/O, and
the store implementation owns payload and metadata I/O.

## Layout

```text
backend/
├── dispatcher/                         # configuration, selection, BackendDispatcher
│   ├── current
│   └── backends/postgresql_persistent.yaml
├── interfaces/
│   ├── backend/interface.py           # abstract Backend contract
│   ├── access/interface.py            # access contract
│   ├── schema/record.py                # shared RecordSchema
│   └── store/interface.py             # backend-neutral storage contract
├── interfaces_impl/
│   ├── access/                         # concrete access implementations
│   └── store/persistent/               # PersistentStorageRecordEntry
└── postgresql_persistent/backend.py    # concrete PostgresqlPersistentBackend composition
```

`BackendConfig` is data-only and `load_backend_config()` returns it.
`BackendDispatcher()` loads this configuration internally. Top-level
`sources/*.py` scripts use only the dispatcher and the selected interfaces:

```python
with BackendDispatcher().get_backend() as backend:
    result = backend.get_document_info(document_ids)
```

`get_backend()` validates the selected `Backend` implementation, loads runtime
options, and delegates to its `create_instance()` factory. The factory opens
both component contexts and exposes them through `access` and `store`.
The backend coordinates those components through `AccessRecordEntryInterface`
and `StorageRecordEntryInterface`. Top-level
scripts retain argument parsing, JSON/text output, and exit status handling; they
do not load configuration or know concrete implementations.

There is no `dispatcher/commands` directory, subprocess delegation, or
`interfaces/store/operations.py` helper layer. Command behavior belongs to the
two interface implementations. `postgresql_persistent` implements the composition factory and owns both lifecycles.

## Interface responsibilities

| Interface | Operations |
| --- | --- |
| `AccessRecordEntryInterface` | Reserve IDs and read, create, update, and delete index entries |
| `StorageRecordEntryInterface` | Create and retrieve documents and chunks, locate regions in parent payloads, and manage record directories |

`AccessRecordEntryInterface` exposes semantic operations and `RecordSchema`.
Query execution, connections, schemas, and credentials belong to the concrete
access implementation.

The backend coordinates both interfaces. URI insertion defaults to `preserveOriginal=1`;
any nonzero value copies the source with `shutil.copyfile()`. Setting it to `0` transfers the
source into storage using `shutil.move()` (rename when the filesystems permit it).
Bulk ingestion appends a reserved `logical_file_uri=<percent-encoded URI>` pair
to metadata. The backend uses that decoded value only as the persisted
`file_uri`; the `-URI` value remains the physical copy/move source. Without a
nonempty decodable pair, the physical URI is persisted unchanged. Metadata,
including the reserved pair, remains otherwise unchanged.
Failed insertion deletes the stored document without restoring a moved source.
Normal deletion also removes stored documents without restoring source files. Stored sizes
and chunk byte ranges refer to the original payload bytes. Inline input continues
to use `prepare_doc_data()` normalization.

The backend calls `AccessRecordEntryInterface.create_unique_ids()` to reserve
an ID. The reservation completes before the store stages the record on the
same volume. The store syncs the record files and publishes the completed
directory with a rename. If a writer stops before the rename, its temporary
directory stays outside the numeric record scan. The backend then passes the resulting `RecordSchema` to
`AccessRecordEntryInterface.create_records_by_ids()`. A failed index write
triggers cleanup of the newly created directory. Document and chunk creation
can run concurrently. Deletion removes storage records before deleting their
index entries. Sync compares stored and indexed records with
`RecordSchema.get_difference()`. An interrupted operation can leave one side ahead of the other,
so deletion can be retried and sync can rebuild the index from storage.

## Schemas

Each storage directory is named after its reserved ID. The shared
`RecordSchema` contains both parts of the stored metadata:

- `record.json` contains `filepath`, `hash`, `generation_id`, `mime_type`, and
  `metadata`. The hash is encoded as hex and the generation UUID as a string.
  Logical URI, input type, and comments are part of `metadata`.
- `record_ext.json` contains `parent_id` and `roi`.

```text
/mnt/file_storage/
├── 41/                         # document, parent_id = 41
│   ├── payload.storage_bin     # full document bytes
│   ├── record.json
│   └── record_ext.json
└── 42/                         # chunk, parent_id = 41
    ├── record.json
    └── record_ext.json         # parent_id and ROI
```

Document and chunk directories are siblings. `RecordSchema.id` parses the
decimal directory name as an integer for both. The access implementation
stores a document ID as `files.id` and the decimal spelling of a chunk ID as
`chunks.chunk_id`. `parent_id = 0` identifies an orphan and keeps it out of the
index. Every document has a payload file, including a zero-byte document.
The store skips directories with nonempty payloads when scanning for children
and confirms the parent from `record_ext.json`. A chunk's `filepath` still
uses the canonical payload path to identify its directory.

For text and code, `RegionOfInterest` locates the chunk bytes in the parent and
stores the parent's MIME type, byte offset, and size in `record_ext.json`. On
read, it validates the MIME type and bounds before returning the bytes. The
agent sends `txt` with the document, code, Markdown, data, web, or unknown group.
When a `txt` input has no useful text MIME mapping, the store uses `text/plain`.

## Configuration

Settings are copied to `/etc/dispatcher` in the image.

- `current` is the active specification or a symlink to one.
- `DISPATCHER_SETTINGS_DIR` selects the settings directory, falling back to the
  bundled settings when unavailable.
- `DISPATCHER_BACKEND` selects `backends/<name>.yaml` instead of `current`.
  Compose defaults to `postgresql_persistent`. The bundled `current` file uses the same settings.
- `name` selects the package exporting a concrete `Backend` implementation.
- `RuntimeConfig` contains only `options` and `spec_path`. All implementation
  settings, including `storage_uri`, are entries in `options`. Only the
  persistent store interprets and requires `storage_uri`.

### Compose integration

Parent stacks declare the dispatcher service and include its dependencies.
See [Compose ownership](../../../README.md#compose-ownership) for the service
contract, examples and test setup.

The packaged RAG stack includes `compose-dependencies.packaged.yaml`. Its initializer
generates a password on first launch. Preserve `dispatcher-credentials`,
`dispatcher-postgres-data` and `documents` together across restarts.

### PostgreSQL

The dispatcher Compose files start PostgreSQL 16 on the private
`dispatcher-db` network. The server stores its data in `dispatcher-postgres-data`.
The dispatcher waits for PostgreSQL, then synchronizes its metadata index from
the document volume before opening the API.

```yaml
name: postgresql_persistent
db_uri: postgresql://postgres:5432/rag_docs_database
db_login_secret: /run/secrets/backend_postgresql_db_login
db_pwd_secret: /run/secrets/backend_postgresql_db_password
storage_uri: /mnt/file_storage
```

Set `DISPATCHER_DB_LOGIN_FILE` and `DISPATCHER_DB_PASSWORD_FILE` to private
credential files before first launch outside local development. The bundled
credentials are public examples. Both services must be able to read the files.
The existing Compose secret names remain valid for overrides. PostgreSQL uses
these credentials to initialize an empty volume. To change the password later,
update the role in PostgreSQL and the corresponding secret together.

To use a different PostgreSQL endpoint, set `db_uri` in the mounted specification
to a reachable PostgreSQL URL or `host:port/database`. The role needs permission
to create tables and sequences. The access layer also accepts `postgresql_db_uri`.

### Upgrading

Use an empty, dedicated PostgreSQL database and a document volume using
`record.json` and `record_ext.json` metadata at `/mnt/file_storage`. On startup the dispatcher creates
`files` and `chunks`, rebuilds the index from the stored records, and advances the
sequence beyond any restored IDs. Retain backups of any existing deployment's
database and document volumes before switching.

## Existing tests

Dispatcher-specific cases live in `tests/functional/`. The functional tester
exercises the running service with disposable PostgreSQL and document storage.
Use the normal configuration for the API contract and PostgreSQL metadata, and
the recovery overlay for partial write and delete failures. See the
[functional test commands](../../../README.md#functional-tests).

## ID selections

`delete_doc -ids`, `get_doc_info -doc_ids`, and `read_id id` receive compact
comma-separated selections, including terminated inclusive ranges such as
`1-5,7,16-22`. ID expressions allow only ASCII digits, commas and hyphens; all whitespace
is rejected. API adapters pass these strings through without expansion.
Backends expand and deduplicate them in first occurrence order using
`common/modules/id_ranges.py`. Open-ended and descending ranges are unsupported.
The Python storage functions also continue to accept iterables of integer IDs.

Only IDs absent from both stores are returned in `not_found`, without failing
the batch. Existing records that remain after a deletion attempt cause an error;
SQL deletion stops when file removal fails, so callers retain Chroma vectors.
The deletion return signature remains unchanged. Read
batches also report payload and ROI errors in `unprocessed`, while keeping
per-record results. Scalar `read_id` requests retain the public plain text
response; list/range requests return JSON encoded in that response text.
`get_docs` keeps its existing `offset`/`limit` pagination contract.
## Document insertion APIs

- `put_doc/v1` accepts `-URI` (required), optional `-doc_type` and `-metadata`, and
  `-preserveOriginal` (`1` by default, `0` to consume the source; any nonzero value copies).
  Metadata may contain the reserved, percent-encoded `logical_file_uri` pair
  described above; this does not add an API parameter.
  The URI script infers a lowercase filename extension
  when `-doc_type` is absent, falling back to `txt` for extensionless files.
  Previously this endpoint defaulted to `txt` without extension inference.
- `put_doc_data/v1` accepts inline `doc_data`, required `-doc_type` (for example
  `base64,txt`), and optional `-metadata` and `-filename`. `put_doc_data.py` reads
  the payload from stdin and calls the existing backend `put_doc_by_data` method.
  A supplied filename becomes `file_uri` in storage metadata and the SQL record;
  base64 decoding still follows `doc_type`. The agent's `rag_add_data` supplies
  a UTC timestamp filename when its caller omits one.

Both schemas are mirrored by the agent's `API/deps/docs_dispatcher` declarations.
The existing backend and store methods carry `preserveOriginal`; no interface
operations were added. API executors keep values in quoted Bash arrays through
argument parsing. The HTTP ambassador keeps the preservation policy off upload
pages and explicitly sends `0` to both single and bulk agent ingestion APIs.
