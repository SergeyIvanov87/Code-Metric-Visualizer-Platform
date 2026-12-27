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
    result = backend.access.get_document_info(backend.store, document_ids)
```

`get_backend()` validates the selected `Backend` implementation, loads runtime
options, and delegates to its `create_instance()` factory. `PostgresqlPersistentBackend`
creates the store and access contexts and yields itself. The context closes the
database session and disposes its engine on exit. Top-level
scripts retain argument parsing, JSON/text output, and exit status handling; they
do not load configuration or know concrete implementations.

There is no `dispatcher/commands` directory, subprocess delegation, or
`interfaces/store/operations.py` helper layer. Command behavior belongs to the
two interface implementations. `postgresql_persistent` implements the composition factory and owns both lifecycles.

## Interface responsibilities

| Interface | Operations |
| --- | --- |
| `AccessRecordEntryInterface` | Create a configured instance, resolve records, create documents, attach chunks, list documents, report document information, delete records, synchronize metadata |
| `StorageRecordEntryInterface` | Create a configured instance, manage directories and metadata, create documents/chunk placeholders, update chunk bounds, locate chunk data, retrieve documents/chunks |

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

Persistent retrieval obtains access records
through `AccessRecordEntryInterface`, validates consistency, and reads each
parent payload once for multiple requested chunks. Document and chunk creation
compensates for failures after ID allocation by removing partial file storage
first and then the database placeholder. Cleanup failures are included in the
operation error. This is still not a distributed
transaction: a process interruption can leave partial state, and deletion is
not atomic across database and filesystem.

Payload naming, creation, reading, writing, sizing, and mutable directory or
metadata operations belong to the persistent implementation. The store
interface contains only backend-neutral operations and its directory iteration
helper. Storage records are data-only; they do not select a backend or perform
filesystem operations. Unused model operations and duplicate interface
convenience methods have been removed. No nonpersistent implementation is added.

## Schemas

Both interfaces declare the shared `RecordSchema` through `record_schema`.

| Meaning | RecordSchema |
| --- | --- |
| ID | `id` |
| Document path | `file_uri` |
| Byte range | `offset`, `size` |
| Parent | `parent_id` |
| Metadata | `metadata` |
| Type | `doc_type` |

Access allocates IDs. A full document's parent ID equals its own ID; chunks
refer to a parent and byte range. In PostgreSQL, `files` stores the unique
payload path, SHA-256 hash, MIME type and generation UUID. The persistent
dispatcher reads its logical URI and input type from the document sidecar.
If the sidecar is missing, it reports the indexed path and MIME type.
`chunks` stores the parent ID, chunk position, hash, generation and JSONB
region of interest and metadata. Its primary key
`{parent_id}:{chunk_index}:{chunk_hash_hex}` identifies the chunk in PostgreSQL.
The persistent store resolves numeric API IDs to file IDs and chunk positions
through its `.chunk-ids` directory. This keeps a numeric handle valid across
content changes and allows deletion to be retried after payload removal.

The persistent layout uses numeric record
directories containing `file_uri`, `parentId`, `offset`, `size`, `metadata`, and
`doc_type` property files. Document bytes are stored under the fixed name
`payload.storage_bin`; chunk records use an empty file with that same name.
`file_uri` contains the unencoded logical path selected from metadata, or the
physical source path when no logical override exists. This format intentionally
does not read the former URI-encoded payload filenames, so pre-existing storage
must be recreated.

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

Stop writes and back up the database and document volume. Use an empty, dedicated
PostgreSQL database and keep the original document volume at `/mnt/file_storage`.
Remove any previous backend selector override. Compose selects the PostgreSQL
specification and the dispatcher adds it to older settings volumes when absent.
Verify the volume mount before starting. On a fresh database the dispatcher
creates `files` and `chunks`. Sync reads persistent payloads and sidecars to
build the index, derives chunk byte ranges and hashes, and advances the ID
sequence beyond any restored storage records.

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
batches also report storage/consistency failures in `unprocessed`, while keeping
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
