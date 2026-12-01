"""
Incremental sync, the content-addressed blob store and hash-keyed derived caches.

The cloud is faked in-process at the HTTP session level, so the real client
code runs end to end and every request is counted by URL.
"""

import hashlib
import io
import json
import zipfile
from collections import Counter
from typing import Dict, Optional

import pytest

import rm_mcp.cache as cache_mod
import rm_mcp.index as index_mod
from rm_mcp.blobstore import BlobHashMismatch, BlobStore, blob_matches, schema3_index_hash
from rm_mcp.clients.cloud import (
    FILES_URL,
    ROOT_PUT_URL,
    ROOT_URL,
    RemarkableClient,
    crc32c_header,
    parse_index,
    serialize_index,
)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeResponse:
    def __init__(self, status_code: int = 200, content: bytes = b""):
        self.status_code = status_code
        self.content = content
        self.text = content.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeCloud:
    """An in-process reMarkable sync API: a blob store plus a root pointer."""

    def __init__(self):
        self.blobs: Dict[str, bytes] = {}
        self.entries: Dict[str, dict] = {}  # doc_id -> root index entry
        self.root_hash = ""
        self.requests: Counter = Counter()
        self.failing: set = set()  # blob hashes that answer 500
        self.corrupt: set = set()  # blob hashes whose bytes come back altered
        # Writes, enforcing the real API's rules (see test_integration.FakeCloud).
        self.generation = 1
        self.methods: Counter = Counter()  # HTTP method -> count
        self.uploads: list = []  # rm-filename of every blob PUT, in order
        self.root_updates = 0  # root PUTs accepted or not
        self.conflicts = 0  # answer this many root PUTs with 412 first

    # --- building the library ---

    def _put(self, data: bytes) -> str:
        digest = sha(data)
        self.blobs[digest] = data
        return digest

    def set_doc(
        self,
        doc_id: str,
        name: str,
        parent: str = "",
        pages: Optional[Dict[str, bytes]] = None,
        folder: bool = False,
        content: Optional[bytes] = None,
        extra: Optional[Dict[str, bytes]] = None,
    ) -> None:
        pages = pages if pages is not None else {f"p-{doc_id}": f"strokes of {doc_id}".encode()}
        metadata = json.dumps(
            {
                "visibleName": name,
                "type": "CollectionType" if folder else "DocumentType",
                "parent": parent,
                "lastModified": "1750000000000",
            }
        ).encode()
        if content is None:
            content = json.dumps({"cPages": {"pages": [{"id": pid} for pid in pages]}}).encode()
        files = [(f"{doc_id}.metadata", metadata)]
        if not folder:
            files.append((f"{doc_id}.content", content))
        files += [(f"{doc_id}/{pid}.rm", data) for pid, data in pages.items()]
        files += list((extra or {}).items())
        doc_entries = [
            {"hash": self._put(data), "type": "0", "id": fid, "subfiles": 0, "size": len(data)}
            for fid, data in files
        ]
        index_bytes = serialize_index(doc_entries, doc_id)
        self.entries[doc_id] = {
            "hash": self._put(index_bytes),
            "type": "0",
            "id": doc_id,
            "subfiles": len(doc_entries),
            "size": sum(e["size"] for e in doc_entries),
        }

    def remove_doc(self, doc_id: str) -> None:
        del self.entries[doc_id]

    def commit(self) -> None:
        ordered = sorted(self.entries.values(), key=lambda e: e["id"])
        self.root_hash = self._put(serialize_index(ordered, "."))
        self.generation += 1

    def doc_index_hash(self, doc_id: str) -> str:
        return self.entries[doc_id]["hash"]

    # --- the session surface requests uses ---

    def mount(self, *args, **kwargs):
        pass

    def request(self, method, url, headers=None, timeout=None, data=None, json=None):
        self.requests[url] += 1
        self.methods[method] += 1
        headers = headers or {}
        if url == ROOT_URL:
            body = _json_dumps({"hash": self.root_hash, "generation": self.generation})
            return FakeResponse(content=body.encode())
        if method == "PUT" and url == ROOT_PUT_URL:
            self.root_updates += 1
            assert headers.get("rm-filename") == "roothash"
            if self.conflicts:
                self.conflicts -= 1
                return FakeResponse(status_code=412, content=b"conflict")
            if json["generation"] != self.generation:
                return FakeResponse(status_code=412, content=b"generation conflict")
            if json["hash"] not in self.blobs:
                return FakeResponse(status_code=400, content=b"root blob not uploaded")
            self.root_hash = json["hash"]
            self.entries = {e["id"]: e for e in parse_index(self.blobs[self.root_hash])}
            self.generation += 1
            body = _json_dumps({"hash": self.root_hash, "generation": self.generation})
            return FakeResponse(content=body.encode())
        digest = url.rsplit("/", 1)[-1]
        if method == "PUT":
            name = headers.get("rm-filename") or ""
            if not name.endswith(
                (".docSchema", ".metadata", ".content", ".pagedata", ".rm", ".pdf", ".epub")
            ):
                return FakeResponse(status_code=400, content=b"unexpected 'rm-filename'")
            if headers.get("x-goog-hash") != crc32c_header(data):
                return FakeResponse(status_code=400, content=b"missing checksum")
            if sha(data) != digest:
                return FakeResponse(status_code=400, content=b"hash does not match body")
            self.blobs[digest] = data
            self.uploads.append(name)
            return FakeResponse()
        if method != "GET":
            return FakeResponse(status_code=405, content=b"method not allowed")
        if digest in self.failing:
            return FakeResponse(status_code=500, content=b"transient")
        if digest not in self.blobs:
            return FakeResponse(status_code=404, content=b"not found")
        payload = self.blobs[digest]
        if digest in self.corrupt:
            payload = payload + b"tampered"
        return FakeResponse(content=payload)

    # --- counting ---

    def total(self) -> int:
        return sum(self.requests.values())

    def reset_counts(self) -> None:
        self.requests.clear()


def _json_dumps(value) -> str:
    return json.dumps(value)


def blob_url(digest: str) -> str:
    return f"{FILES_URL}/{digest}"


def file_hash(cloud: FakeCloud, doc_id: str, suffix: str) -> str:
    index = cloud.blobs[cloud.doc_index_hash(doc_id)].decode()
    for line in index.splitlines():
        parts = line.split(":")
        if len(parts) == 5 and parts[2].endswith(suffix):
            return parts[0]
    raise AssertionError(f"no {suffix} entry")


def metadata_hash(cloud: FakeCloud, doc_id: str) -> str:
    return file_hash(cloud, doc_id, ".metadata")


def content_hash(cloud: FakeCloud, doc_id: str) -> str:
    return file_hash(cloud, doc_id, ".content")


def make_library(n: int) -> FakeCloud:
    cloud = FakeCloud()
    for i in range(n):
        cloud.set_doc(f"doc-{i:04d}", f"Note {i}")
    cloud.commit()
    return cloud


@pytest.fixture
def state(tmp_path):
    index = index_mod.DocumentIndex(str(tmp_path / "state.db"))
    yield index
    index.close()


def make_client(
    cloud: FakeCloud, state, tmp_path, blob_dir: Optional[str] = "blobs"
) -> RemarkableClient:
    """A real client on the fake cloud. blob_dir=None runs without a blob store."""
    store = BlobStore(tmp_path / blob_dir, max_bytes=500 * 1024 * 1024) if blob_dir else None
    client = RemarkableClient(
        device_token="",
        user_token="token",
        blob_store=store,
        state_store=state,
    )
    client._session = cloud
    return client


def by_id(docs) -> Dict[str, object]:
    return {d.id: d for d in docs}


# =============================================================================
# Incremental sync
# =============================================================================


class TestIncrementalSync:
    def test_cold_start_fetches_every_blob_once(self, tmp_path, state):
        cloud = make_library(1000)
        client = make_client(cloud, state, tmp_path)

        docs = client.get_meta_items()

        assert len(docs) == 1000
        # root pointer + root index + (document index, metadata, .content) per document
        assert cloud.total() == 2 + 3 * 1000
        assert max(cloud.requests.values()) == 1

    # Without a blob store too: the diff alone must avoid refetching unchanged
    # documents, not the disk cache absorbing a full refetch.
    @pytest.mark.parametrize("blob_dir", ["blobs", None])
    def test_one_changed_document_costs_only_its_own_blobs(self, tmp_path, state, blob_dir):
        cloud = make_library(1000)
        client = make_client(cloud, state, tmp_path, blob_dir=blob_dir)
        client.get_meta_items()
        cloud.reset_counts()

        cloud.set_doc("doc-0500", "Renamed note", pages={"added": b"new page"})
        cloud.commit()
        docs = client.get_meta_items()

        assert by_id(docs)["doc-0500"].name == "Renamed note"
        # The root pointer, the new root index, then only this document's
        # index, metadata and .content. Nothing for the other 999.
        assert cloud.requests == Counter(
            {
                ROOT_URL: 1,
                blob_url(cloud.root_hash): 1,
                blob_url(cloud.doc_index_hash("doc-0500")): 1,
                blob_url(metadata_hash(cloud, "doc-0500")): 1,
                blob_url(content_hash(cloud, "doc-0500")): 1,
            }
        )
        assert cloud.total() <= 5

    def test_unchanged_root_costs_one_request(self, tmp_path, state):
        cloud = make_library(50)
        client = make_client(cloud, state, tmp_path)
        client.get_meta_items()
        cloud.reset_counts()

        docs = client.get_meta_items()

        assert len(docs) == 50
        assert cloud.total() == 1

    def test_restart_with_persisted_state_and_no_changes_costs_one_request(self, tmp_path, state):
        cloud = make_library(1000)
        make_client(cloud, state, tmp_path).get_meta_items()
        cloud.reset_counts()

        # A new process: fresh client, fresh (empty) blob store, same SQLite db.
        restarted = make_client(cloud, state, tmp_path, blob_dir="other-blobs")
        docs = restarted.get_meta_items()

        assert len(docs) == 1000
        assert cloud.requests == Counter({ROOT_URL: 1})
        assert by_id(docs)["doc-0007"].name == "Note 7"

    def test_restart_with_one_change_is_incremental(self, tmp_path, state):
        cloud = make_library(200)
        make_client(cloud, state, tmp_path).get_meta_items()
        cloud.set_doc("doc-0003", "Edited while we were down")
        cloud.commit()
        cloud.reset_counts()

        docs = make_client(cloud, state, tmp_path, blob_dir=None).get_meta_items()

        assert by_id(docs)["doc-0003"].name == "Edited while we were down"
        assert cloud.total() <= 5

    def test_deleted_document_disappears(self, tmp_path, state):
        cloud = make_library(20)
        client = make_client(cloud, state, tmp_path)
        client.get_meta_items()

        cloud.remove_doc("doc-0011")
        cloud.commit()
        docs = client.get_meta_items()

        assert "doc-0011" not in by_id(docs)
        assert len(docs) == 19
        # ...and stays gone after a restart
        restarted = make_client(cloud, state, tmp_path).get_meta_items()
        assert "doc-0011" not in by_id(restarted)

    def test_transient_metadata_failure_keeps_the_previous_version(self, tmp_path, state):
        cloud = make_library(20)
        client = make_client(cloud, state, tmp_path)
        client.get_meta_items()

        cloud.set_doc("doc-0004", "New name")
        cloud.commit()
        cloud.failing.add(metadata_hash(cloud, "doc-0004"))
        docs = by_id(client.get_meta_items())

        assert docs["doc-0004"].name == "Note 4"
        assert docs["doc-0004"].stale is True
        assert len(docs) == 20

        # Once the cloud recovers, the next sync retries the document even
        # though the root hash has not moved.
        cloud.failing.clear()
        docs = by_id(client.get_meta_items())
        assert docs["doc-0004"].name == "New name"
        assert docs["doc-0004"].stale is False

    def test_transient_index_failure_keeps_the_previous_version(self, tmp_path, state):
        cloud = make_library(20)
        client = make_client(cloud, state, tmp_path)
        client.get_meta_items()

        cloud.set_doc("doc-0009", "Changed")
        cloud.commit()
        cloud.failing.add(cloud.doc_index_hash("doc-0009"))
        docs = by_id(client.get_meta_items())

        assert docs["doc-0009"].name == "Note 9"
        assert docs["doc-0009"].stale is True

    def test_failed_document_is_retried_after_a_restart(self, tmp_path, state):
        cloud = make_library(10)
        client = make_client(cloud, state, tmp_path)
        client.get_meta_items()
        cloud.set_doc("doc-0002", "Retry me")
        cloud.commit()
        cloud.failing.add(metadata_hash(cloud, "doc-0002"))
        client.get_meta_items()

        cloud.failing.clear()
        docs = by_id(make_client(cloud, state, tmp_path).get_meta_items())
        assert docs["doc-0002"].name == "Retry me"

    def test_changed_document_loses_its_old_searchable_text(self, tmp_path, state):
        cloud = make_library(5)
        client = make_client(cloud, state, tmp_path)
        client.get_meta_items()
        state.upsert_document("doc-0001", doc_hash=cloud.doc_index_hash("doc-0001"))
        state.upsert_page("doc-0001", 0, "words that get deleted", "typed_text")

        cloud.set_doc("doc-0001", "Rewritten")
        cloud.commit()
        client.get_meta_items()

        assert state.search("deleted") == []
        assert state.get_document_hash("doc-0001") == cloud.doc_index_hash("doc-0001")

    def test_rename_and_move_keep_the_id(self, tmp_path, state):
        from rm_mcp.library import Library

        cloud = FakeCloud()
        cloud.set_doc("folder-a", "Work", folder=True)
        cloud.set_doc("folder-b", "Archive", folder=True)
        cloud.set_doc("n1", "Draft", parent="folder-a")
        cloud.commit()
        client = make_client(cloud, state, tmp_path)
        before = Library(client.get_meta_items()).get("n1")

        cloud.set_doc("n1", "Final", parent="folder-b")
        cloud.commit()
        after = Library(client.get_meta_items()).get("n1")

        assert before.path == "/Work/Draft"
        assert after.path == "/Archive/Final"
        assert after.id == before.id == "n1"
        assert after.name == "Final"
        assert after.kind == "notebook"
        assert after.hash == cloud.doc_index_hash("n1")
        assert after.hash != before.hash


class TestPageCountFromContent:
    """Sync reads each new or changed document's .content for its page count and type."""

    def sync_one(self, tmp_path, state, content: bytes, extra=None):
        cloud = FakeCloud()
        cloud.set_doc("d", "Doc", pages={}, content=content, extra=extra)
        cloud.commit()
        client = make_client(cloud, state, tmp_path)
        return client.get_meta_items()[0]

    def test_cpages_count_skips_deleted_pages(self, tmp_path, state):
        content = json.dumps(
            {
                "cPages": {
                    "pages": [
                        {"id": "a"},
                        {"id": "b", "deleted": {"timestamp": "1:2", "value": 1}},
                        {"id": "c"},
                    ]
                }
            }
        ).encode()
        doc = self.sync_one(tmp_path, state, content)
        assert doc.page_count == 2

    def test_format_one_page_list(self, tmp_path, state):
        content = json.dumps({"pages": ["a", "b", "c"], "fileType": "notebook"}).encode()
        assert self.sync_one(tmp_path, state, content).page_count == 3

    def test_page_count_field(self, tmp_path, state):
        content = json.dumps({"fileType": "pdf", "pageCount": 7}).encode()
        doc = self.sync_one(tmp_path, state, content)
        assert doc.page_count == 7
        assert doc.file_type == "pdf"

    def test_unknown_page_count_is_none(self, tmp_path, state):
        assert self.sync_one(tmp_path, state, b"{}").page_count is None
        assert self.sync_one(tmp_path, state, b"not json").page_count is None

    def test_folders_have_no_content_and_cost_no_request_for_it(self, tmp_path, state):
        cloud = FakeCloud()
        cloud.set_doc("f", "Folder", folder=True, pages={})
        cloud.commit()
        client = make_client(cloud, state, tmp_path)
        [folder] = client.get_meta_items()
        assert folder.page_count is None
        assert cloud.total() == 4  # root pointer, root index, folder index, metadata

    def test_library_and_list_carry_the_page_count(self, tmp_path, state):
        from rm_mcp.library import Library

        cloud = FakeCloud()
        cloud.set_doc("n", "Notes", pages={"p1": b"a", "p2": b"b", "p3": b"c"})
        cloud.commit()
        entry = Library(make_client(cloud, state, tmp_path).get_meta_items()).get("n")
        assert entry.page_count == 3

    def test_records_from_before_page_counts_are_refetched_once(self, tmp_path, state):
        cloud = make_library(3)
        make_client(cloud, state, tmp_path).get_meta_items()
        # Simulate state persisted by the previous version: no content info.
        root, records = state.load_sync_state()
        for record in records.values():
            record.pop("content", None)
            record.pop("v", None)
        state.save_sync_state(root, records, [])
        cloud.reset_counts()

        docs = make_client(cloud, state, tmp_path, blob_dir=None).get_meta_items()

        assert all(d.page_count == 1 for d in docs)
        # The root pointer and root index, then the three documents again.
        assert cloud.total() == 2 + 3 * 3
        cloud.reset_counts()
        make_client(cloud, state, tmp_path, blob_dir=None).get_meta_items()
        assert cloud.total() == 1


class TestCollectionCacheUsesIncrementalSync:
    def test_incomplete_sync_is_retried_with_an_unchanged_root(self, tmp_path, state, monkeypatch):
        import rm_mcp.api as api_mod

        cloud = make_library(10)
        client = make_client(cloud, state, tmp_path)
        monkeypatch.setattr(api_mod, "_client_singleton", client)
        monkeypatch.setattr(cache_mod, "_CACHE_TTL_SECONDS", 0)
        cache_mod.invalidate_collection_cache()
        try:
            cache_mod.get_cached_collection()
            cloud.set_doc("doc-0006", "Arrives late")
            cloud.commit()
            cloud.failing.add(metadata_hash(cloud, "doc-0006"))
            _client, collection = cache_mod.get_cached_collection()
            assert by_id(collection)["doc-0006"].stale is True

            cloud.failing.clear()
            _client, collection = cache_mod.get_cached_collection()

            assert by_id(collection)["doc-0006"].name == "Arrives late"
        finally:
            cache_mod.invalidate_collection_cache()

    def test_ttl_expiry_with_one_change(self, tmp_path, state, monkeypatch):
        import rm_mcp.api as api_mod

        cloud = make_library(300)
        client = make_client(cloud, state, tmp_path, blob_dir=None)
        monkeypatch.setattr(api_mod, "_client_singleton", client)
        monkeypatch.setattr(cache_mod, "_CACHE_TTL_SECONDS", 0)
        cache_mod.invalidate_collection_cache()
        try:
            cache_mod.get_cached_collection()
            cloud.set_doc("doc-0100", "Changed")
            cloud.commit()
            cloud.reset_counts()

            _client, collection = cache_mod.get_cached_collection()

            assert by_id(collection)["doc-0100"].name == "Changed"
            assert cloud.total() <= 5
        finally:
            cache_mod.invalidate_collection_cache()


# =============================================================================
# Downloads
# =============================================================================


class TestDownload:
    def test_download_raises_when_a_blob_fails(self, tmp_path, state):
        cloud = FakeCloud()
        cloud.set_doc("nb", "Notebook", pages={"p1": b"one", "p2": b"two"})
        cloud.commit()
        client = make_client(cloud, state, tmp_path)
        doc = client.get_meta_items()[0]

        cloud.failing.add(sha(b"two"))
        with pytest.raises(RuntimeError):
            client.download(doc)

    def test_download_reads_blobs_from_the_store(self, tmp_path, state):
        cloud = FakeCloud()
        cloud.set_doc("nb", "Notebook", pages={"p1": b"one"})
        cloud.commit()
        client = make_client(cloud, state, tmp_path)
        doc = client.get_meta_items()[0]
        client.download(doc)
        cloud.reset_counts()

        raw = client.download(doc)

        assert cloud.total() == 0
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            assert zf.read("nb/p1.rm") == b"one"

    @pytest.mark.parametrize("blob_dir", ["blobs", None])
    def test_corrupted_network_bytes_are_rejected(self, tmp_path, state, blob_dir):
        cloud = FakeCloud()
        cloud.set_doc("nb", "Notebook", pages={"p1": b"one"})
        cloud.commit()
        client = make_client(cloud, state, tmp_path, blob_dir=blob_dir)
        doc = client.get_meta_items()[0]

        cloud.corrupt.add(sha(b"one"))
        with pytest.raises(RuntimeError):
            client.download(doc)


# =============================================================================
# Schema 3 indexes
#
# Accounts that synced before schema 4 still hold schema 3 indexes, for the root
# and for documents not edited since. Those are addressed by the SHA-256 of their
# entry hashes ordered by entry id (rmapi's HashEntries), not of their bytes.
# =============================================================================


def schema3_index(entries) -> bytes:
    """A schema 3 index: a version line, then entries, no summary line."""
    lines = ["3"] + [
        f"{e['hash']}:{e['type']}:{e['id']}:{e['subfiles']}:{e['size']}" for e in entries
    ]
    return ("\n".join(lines) + "\n").encode()


def schema3_digest(entries) -> str:
    """HashEntries, written independently of the code under test."""
    ordered = sorted(entries, key=lambda e: e["id"])
    return sha(b"".join(bytes.fromhex(e["hash"]) for e in ordered))


def to_schema3(cloud: FakeCloud, root: bool = True) -> None:
    """Rewrite a library's document indexes (and, with root, its root index) as schema 3."""
    for entry in cloud.entries.values():
        doc_entries = parse_index(cloud.blobs[entry["hash"]])
        digest = schema3_digest(doc_entries)
        cloud.blobs[digest] = schema3_index(doc_entries)
        entry["hash"] = digest
    if root:
        ordered = sorted(cloud.entries.values(), key=lambda e: e["id"])
        digest = schema3_digest(ordered)
        cloud.blobs[digest] = schema3_index(ordered)
        cloud.root_hash = digest
    else:
        cloud.commit()


def sample_entries():
    return [
        {"hash": sha(name.encode()), "type": "0", "id": name, "subfiles": 0, "size": len(name)}
        for name in ("b.metadata", "a.content", "c/p1.rm")
    ]


class TestSchema3IndexHash:
    def test_hash_is_taken_over_the_entry_hashes_ordered_by_id(self):
        entries = sample_entries()
        shuffled = [entries[2], entries[0], entries[1]]

        assert schema3_index_hash(schema3_index(entries)) == schema3_digest(entries)
        assert schema3_index_hash(schema3_index(shuffled)) == schema3_digest(entries)

    def test_blob_matches_under_either_rule(self):
        entries = sample_entries()
        index = schema3_index(entries)

        assert blob_matches(b"some file", sha(b"some file"))
        assert blob_matches(index, schema3_digest(entries))
        assert blob_matches(index, sha(index))
        assert blob_matches(serialize_index(entries, "."), sha(serialize_index(entries, ".")))
        assert not blob_matches(b"some file", schema3_digest(entries))

    def test_an_altered_entry_hash_does_not_match(self):
        entries = sample_entries()
        digest = schema3_digest(entries)
        entries[1] = {**entries[1], "hash": sha(b"another file")}

        assert not blob_matches(schema3_index(entries), digest)

    @pytest.mark.parametrize(
        "data",
        [
            b"",
            b"3\nnot an entry\n",
            b"3\n" + b"A" * 64 + b":0:id:0:1\n",  # upper case is not a hash
            b"4\n0:.:1:1\n" + b"a" * 64 + b":0:id:0:1\n",  # schema 4
            b"3\n" + b"a" * 64 + b":0:id:0:1\ntrailing junk\n",
        ],
    )
    def test_bytes_that_are_not_a_schema3_index_have_no_schema3_hash(self, data):
        assert schema3_index_hash(data) is None

    def test_an_empty_schema3_index_hashes_no_entries(self):
        assert schema3_index_hash(b"3\n") == sha(b"")


class TestSchema3Library:
    def test_a_library_with_a_schema3_root_and_documents_loads(self, tmp_path, state):
        cloud = make_library(3)
        to_schema3(cloud)
        client = make_client(cloud, state, tmp_path)

        docs = client.get_meta_items()

        assert sorted(d.id for d in docs) == ["doc-0000", "doc-0001", "doc-0002"]
        assert client.sync_complete

    def test_a_schema4_root_over_schema3_documents_loads_every_document(self, tmp_path, state):
        cloud = make_library(3)
        to_schema3(cloud, root=False)
        client = make_client(cloud, state, tmp_path)

        docs = client.get_meta_items()

        assert len(docs) == 3
        assert client.sync_complete
        assert not any(d.stale for d in docs)

    def test_a_schema3_document_downloads(self, tmp_path, state):
        cloud = FakeCloud()
        cloud.set_doc("nb", "Notebook", pages={"p1": b"one"})
        cloud.commit()
        to_schema3(cloud)
        client = make_client(cloud, state, tmp_path)
        doc = client.get_meta_items()[0]

        with zipfile.ZipFile(io.BytesIO(client.download(doc))) as zf:
            assert zf.read("nb/p1.rm") == b"one"

    def test_schema3_indexes_are_cached_and_reused(self, tmp_path, state):
        cloud = make_library(2)
        to_schema3(cloud)
        client = make_client(cloud, state, tmp_path)
        client.get_meta_items()
        root_url = blob_url(cloud.root_hash)
        assert cloud.requests[root_url] == 1

        fresh = make_client(cloud, state, tmp_path)  # same blob directory
        fresh.get_meta_items()

        assert cloud.requests[root_url] == 1

    @pytest.mark.parametrize("blob_dir", ["blobs", None])
    def test_a_tampered_schema3_root_is_rejected(self, tmp_path, state, blob_dir):
        cloud = make_library(2)
        to_schema3(cloud)
        entries = parse_index(cloud.blobs[cloud.root_hash])
        entries[0] = {**entries[0], "hash": sha(b"substituted")}
        cloud.blobs[cloud.root_hash] = schema3_index(entries)
        client = make_client(cloud, state, tmp_path, blob_dir=blob_dir)

        with pytest.raises(RuntimeError, match="hash check"):
            client.get_meta_items()


# =============================================================================
# Content-addressed blob store
# =============================================================================


class TestBlobStore:
    def test_round_trip(self, tmp_path):
        store = BlobStore(tmp_path / "s", max_bytes=1024)
        store.put(sha(b"hello"), b"hello")
        assert store.get(sha(b"hello")) == b"hello"

    def test_put_rejects_bytes_that_do_not_match_the_hash(self, tmp_path):
        store = BlobStore(tmp_path / "s", max_bytes=1024)
        with pytest.raises(BlobHashMismatch):
            store.put(sha(b"hello"), b"goodbye")
        assert store.get(sha(b"hello")) is None

    def test_schema3_index_round_trips_under_its_entry_hash_digest(self, tmp_path):
        store = BlobStore(tmp_path / "s", max_bytes=1024 * 1024)
        entries = sample_entries()
        index, digest = schema3_index(entries), schema3_digest(entries)

        store.put(digest, index)

        assert store.get(digest) == index

    def test_put_rejects_a_schema3_index_under_the_wrong_digest(self, tmp_path):
        store = BlobStore(tmp_path / "s", max_bytes=1024 * 1024)
        entries = sample_entries()

        with pytest.raises(BlobHashMismatch):
            store.put(sha(b"something else"), schema3_index(entries))

    def test_corrupted_schema3_file_on_disk_is_never_served(self, tmp_path):
        store = BlobStore(tmp_path / "s", max_bytes=1024 * 1024)
        entries = sample_entries()
        digest = schema3_digest(entries)
        store.put(digest, schema3_index(entries))
        entries[0] = {**entries[0], "hash": sha(b"substituted")}
        store.path_for(digest).write_bytes(schema3_index(entries))

        assert store.get(digest) is None
        assert not store.path_for(digest).exists()

    def test_corrupted_file_on_disk_is_never_served(self, tmp_path):
        store = BlobStore(tmp_path / "s", max_bytes=1024)
        digest = sha(b"hello")
        store.put(digest, b"hello")
        path = store.path_for(digest)
        path.write_bytes(b"hellO")

        assert store.get(digest) is None
        assert not path.exists()

    def test_evicts_least_recently_used_past_the_cap(self, tmp_path):
        store = BlobStore(tmp_path / "s", max_bytes=25)
        blobs = [bytes([65 + i]) * 10 for i in range(3)]
        store.put(sha(blobs[0]), blobs[0])
        store.put(sha(blobs[1]), blobs[1])
        store.get(sha(blobs[0]))  # 0 is now more recent than 1
        store.put(sha(blobs[2]), blobs[2])

        assert store.get(sha(blobs[1])) is None
        assert store.get(sha(blobs[0])) == blobs[0]
        assert store.get(sha(blobs[2])) == blobs[2]
        assert store.total_bytes <= 25

    def test_survives_a_restart(self, tmp_path):
        BlobStore(tmp_path / "s", max_bytes=1024).put(sha(b"kept"), b"kept")
        assert BlobStore(tmp_path / "s", max_bytes=1024).get(sha(b"kept")) == b"kept"

    def test_cap_from_config(self, tmp_path, monkeypatch):
        from rm_mcp import blobstore

        monkeypatch.setenv("REMARKABLE_BLOB_CACHE_MB", "7")
        blobstore.reset_default_store()
        assert blobstore.get_default_store().max_bytes == 7 * 1024 * 1024


# =============================================================================
# Hash-keyed derived caches
# =============================================================================


def notebook_zip(pages: Dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(
            "doc.content", json.dumps({"cPages": {"pages": [{"id": pid} for pid in pages]}})
        )
        for pid, data in pages.items():
            zf.writestr(f"doc/{pid}.rm", data)
    return buffer.getvalue()


@pytest.fixture
def fresh_index(tmp_path):
    saved = index_mod._instance
    index_mod._instance = None
    index = index_mod.initialize(str(tmp_path / "index.db"))
    cache_mod.clear_page_ocr_cache()
    yield index
    cache_mod.clear_page_ocr_cache()
    index_mod.close()
    index_mod._instance = saved


class TestHashKeyedCaches:
    def test_edited_page_ocr_is_not_served(self, fresh_index):
        cache_mod.cache_page_ocr("doc", 1, "sampling", "old text", page_hash=sha(b"v1"))

        assert cache_mod.get_cached_page_ocr("doc", 1, "sampling", page_hash=sha(b"v2")) is None
        assert (
            cache_mod.get_cached_page_ocr("doc", 1, "sampling", page_hash=sha(b"v1")) == "old text"
        )

    def test_edited_page_ocr_is_not_served_after_restart(self, fresh_index):
        cache_mod.cache_page_ocr("doc", 1, "sampling", "old text", page_hash=sha(b"v1"))
        cache_mod.clear_page_ocr_cache()  # drop L1, as a restart would

        assert cache_mod.get_cached_page_ocr("doc", 1, "sampling", page_hash=sha(b"v2")) is None
        assert (
            cache_mod.get_cached_page_ocr("doc", 1, "sampling", page_hash=sha(b"v1")) == "old text"
        )

    def test_page_ocr_survives_edits_to_other_pages(self, fresh_index):
        cache_mod.cache_page_ocr("doc", 2, "sampling", "page two", page_hash=sha(b"p2"))
        cache_mod.clear_page_ocr_cache()
        # Page 1 was edited, page 2 was not: page 2 is still served.
        assert (
            cache_mod.get_cached_page_ocr("doc", 2, "sampling", page_hash=sha(b"p2")) == "page two"
        )

    def test_page_hashes_follow_page_bytes(self, tmp_path):
        from rm_mcp.extract.notebook import get_page_hashes

        path = tmp_path / "a.zip"
        path.write_bytes(notebook_zip({"p1": b"first", "p2": b"second"}))
        assert get_page_hashes(path) == [sha(b"first"), sha(b"second")]
