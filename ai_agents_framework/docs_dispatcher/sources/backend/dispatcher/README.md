# Dispatcher backend composition

The `postgresql_persistent` backend pairs PostgreSQL with persistent
file storage. Its `PostgresqlPersistentBackend` implements
the abstract `Backend` contract and coordinates operations across the selected
access and store implementations, which own SQL and payload I/O respectively.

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
│   ├── access/postgresql/              # PostgresqlAccessRecordEntry and SQL models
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
options, and delegates to its `create_instance()` factory. `PostgresqlPersistentBackend`
opens the store context and opens an access context for each database operation.
Each access context closes its session and disposes its engine. Top-level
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

PostgreSQL access embeds the former CRUD functions as instance methods. There is no
separate `crud.py` forwarding layer. SQL execution, engine creation, schema
migration, and credentials remain private to the implementation; the generic
access contract exposes semantic operations and plain records.

Cross-store operations receive the other interface explicitly. PostgreSQL access
never imports a concrete store. URI insertion defaults to `preserveOriginal=1`;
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

PostgreSQL reserves IDs through its sequence in a standalone transaction.
After that transaction closes, the persistent store writes the payload and
record metadata. The dispatcher then opens a new transaction to index the
stored record. A failed insert triggers cleanup of the newly created
directory, and the sequence retains the reserved ID. Document and chunk
creation can run concurrently. Deletion removes storage records before
deleting the corresponding index entries. Sync scans the store and reconciles
the index. An interrupted operation can leave one side ahead of the other,
so deletion can be retried and sync can rebuild the index from storage.

## Schemas

Each numeric storage directory is named after its reserved ID. Its
`record.json` contains `filepath`, `hash`, `generation_id`, `mime_type`,
`parent_id`, `roi`, and `metadata`. The hash is encoded as hex and the generation
UUID as a string. Logical URI, input type, and comments are part of `metadata`.

A document has `parent_id = 0` and an empty ROI. Its bytes live in
`payload.storage_bin`. A chunk has a parent document ID, that document's
filepath and generation, and a byte-range ROI with `offset` and `size`.
The store finds children by scanning the stored records for the matching
`parent_id`. It reads chunk data from the parent payload.

The dispatcher copies stored fields into the `files` and `chunks` tables. For
persistent records the database key is the directory basename, as a bigint
for files and text for chunks. The database access layer also supports file
syncs that lack a persistent directory. Those chunk IDs are derived from the
parent ID, canonical ROI, and content hash.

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
`record.json` metadata at `/mnt/file_storage`. On startup the dispatcher creates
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
