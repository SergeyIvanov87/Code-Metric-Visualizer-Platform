import base64
import json
import shutil
import tempfile
from pathlib import Path
from urllib.parse import quote

import dispatcher_api as api


def test_inline_base64_keeps_filename_and_decodes_payload(created_record_ids):
    content = "document α".encode()
    filename = 'provided "document":txt'
    uid = api.put_doc_as_doc_data(
        base64.b64encode(content).decode(), doc_type="base64,txt", filename=filename
    )
    created_record_ids.append(uid)
    assert (api.record_dir(uid) / "payload.storage_bin").read_bytes() == content
    info = api.execute_json_api("get_doc_info", {"-doc_ids": uid})[str(uid)]["info"]
    assert (info["file_uri"], info["type"]) == (filename, "base64,txt")


def test_empty_document_still_has_a_payload_file(created_record_ids):
    with tempfile.NamedTemporaryFile(dir=api.STORAGE_ROOT, suffix=".txt") as source:
        Path(source.name).chmod(0o644)
        doc = api.put_doc_by_uri(source.name)
        created_record_ids.append(doc)

    api.assert_document_storage(doc, "")
    info = api.execute_json_api("get_doc_info", {"-doc_ids": doc})
    assert info["found"] == [doc]
    assert info[str(doc)]["info"]["chunks"] == []


def test_uri_keeps_bytes_and_logical_name_and_chunk_byte_bounds(created_record_ids):
    content = " \r\n\tдокумент α selected\u2003\r\n"
    logical_name = "logical directory/compose,analysis=api.yaml"
    metadata = "document metadata,logical_file_uri=" + quote(logical_name, safe="/")
    with tempfile.TemporaryDirectory(dir=api.STORAGE_ROOT) as staging:
        Path(staging).chmod(0o755)
        nested = Path(staging).joinpath(*["segment" * 11] * 3)
        nested.mkdir(parents=True)
        source = nested / 'source "quoted".MD'
        source.write_bytes(content.encode())
        assert len(str(source).encode()) > 255
        doc = api.put_doc_by_uri(str(source), metadata)
        created_record_ids.append(doc)
        assert source.read_bytes() == content.encode()

    api.assert_document_storage(doc, content, metadata=metadata, doc_type="md")
    assert api.read_storage_record(doc)["metadata"]["file_uri"] == logical_name
    info = api.execute_json_api("get_doc_info", {"-doc_ids": doc})[str(doc)]["info"]
    assert info["file_uri"] == logical_name

    with tempfile.NamedTemporaryFile(dir=api.STORAGE_ROOT, mode="w") as meta:
        meta.write("chunk comment")
        meta.flush()
        Path(meta.name).chmod(0o644)
        chunk = api.attach_chunk(doc, "selected", meta.name)
    created_record_ids.append(chunk)
    api.assert_chunk_storage(chunk, doc, content, "selected", "chunk comment")
    assert api.execute_text_api("read_id", {"id": chunk}) == "selected"

    before = api.storage_record_ids()
    rejected = api.execute_json_api("attach_doc_chunk", {"-doc_id": doc, "doc_data": "absent"})
    assert rejected["error_code"] == -1
    assert "cannot be found" in rejected["error_msg"]
    assert api.storage_record_ids() == before
    assert api.execute_json_api("get_doc_info", {"-doc_ids": doc})[str(doc)]["info"]["chunks"] == [chunk]


def test_bounded_ranges_preserve_request_order_and_delete_once(created_record_ids):
    start = max(api.storage_record_ids(), default=0) + 1
    first, second, child, absent = range(start, start + 4)
    created_record_ids.extend([first, second, child])
    api.create_storage_document(first, "first.txt", "first")
    api.create_storage_document(second, "second.txt", "second")
    api.create_storage_chunk(child, first, "first", "fir")
    assert api.sync()["created"] == 3
    selection = f"{second}-{absent},{first}-{second}"
    info = api.execute_json_api("get_doc_info", {"-doc_ids": selection})
    assert info["found"] == [second, first]
    assert info["not_found"] == [child, absent]
    assert [int(key) for key in info if key.isdigit()] == [second, child, absent, first]

    batch = api.execute_json_api("read_id", {"id": selection})
    assert batch["error_code"] == 0
    assert batch["not_found"] == [absent] and batch["unprocessed"] == []
    assert list(map(int, batch["records"])) == [second, child, absent, first]
    for uid, context in [(first, "first"), (second, "second"), (child, "fir")]:
        assert batch["records"][str(uid)]["context"] == context

    for command, option in [("get_doc_info", "-doc_ids"), ("read_id", "id"), ("delete_doc", "-ids")]:
        for invalid in [f" {first},{second}", f"{first}, {second}"]:
            response = api.execute_json_api(command, {option: json.dumps(invalid)})
            assert response["error_code"] != 0, (command, invalid, response)
    assert api.execute_text_api("read_id", {"id": first}) == "first"
    result = api.execute_json_api("delete_doc", {"-ids": selection})
    assert result == {"error_code": 0, "deleted from DB": 3, "deleted from storage": 3, "not_found": [absent]}
    again = api.execute_json_api("delete_doc", {"-ids": selection})
    assert again["error_code"] == 0 and again["not_found"] == [second, child, absent, first]
    api.assert_storage_absent(first, second, child)


def test_partial_reads_distinguish_missing_and_unreadable_ids(created_record_ids):
    doc = api.put_doc_as_doc_data("α_first_second")
    created_record_ids.append(doc)
    indexed, stored, bad, absent = range(doc + 1, doc + 5)
    content = "α_first_second"
    created_record_ids.extend([indexed, stored, bad])
    api.create_storage_chunk(indexed, doc, content, "first")
    assert api.sync()["created"] == 1
    shutil.rmtree(api.record_dir(indexed))
    for uid in (stored, bad):
        api.create_storage_chunk(uid, doc, content, "second")
    invalid = api.read_storage_record(bad)
    invalid["roi"]["size"] = 999
    api.write_storage_record(bad, invalid)

    selection = f"{doc},{indexed},{stored},{bad},{absent},{doc}"
    batch = api.execute_json_api("read_id", {"id": selection})
    assert batch["error_code"] == -1
    assert batch["not_found"] == [indexed, absent] and batch["unprocessed"] == [bad]
    for uid, kind, value in [(doc, "document", content), (stored, "chunk", "second")]:
        record = batch["records"][str(uid)]
        assert (record["record_type"], record["parent_id"], record["context"]) == (kind, doc, value)
    assert "exceeds parent document size" in batch["records"][str(bad)]["error_msg"]

    api.create_storage_chunk(indexed, doc, content, "second")
    batch = api.execute_json_api("read_id", {"id": f"{doc},{indexed}"})
    assert batch["error_code"] == -1 and batch["unprocessed"] == [indexed]
    assert "inconsistent ROI" in batch["records"][str(indexed)]["error_msg"]
    assert api.sync()["updated"] == 1
    assert api.execute_text_api("read_id", {"id": indexed}) == "second"


def test_delete_records_present_in_only_one_store(created_record_ids):
    indexed = max(api.storage_record_ids(), default=0) + 1
    absent = indexed + 1
    stored = indexed + 2
    created_record_ids.extend([indexed, stored])
    api.create_storage_document(indexed, "indexed.txt", "index")
    assert api.sync()["created"] == 1
    shutil.rmtree(api.record_dir(indexed))
    api.create_storage_document(stored, "orphan.txt", "orphan")
    result = api.execute_json_api("delete_doc", {"-ids": f"{indexed}-{stored}"})
    assert result == {"error_code": 0, "deleted from DB": 1, "deleted from storage": 1, "not_found": [absent]}
    api.assert_storage_absent(indexed, stored)
