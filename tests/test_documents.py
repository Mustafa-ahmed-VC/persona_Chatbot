"""Phase 2: upload → parse → chunk → embed → Qdrant, validation, duplicates, deletes."""

import io
import zipfile
from pathlib import Path
from typing import Any

import docx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient, models

from app.core.config import get_settings
from app.rag.embedder import Embedder
from app.rag.vector_store import get_vector_store
from app.services import ingestion

API = "/api/v1"
ESSAY = (
    "Markets are conversations. Prices are arguments people make with money.\n\n"
    "I distrust any model that cannot say when it would be wrong."
)


def _pdf(text: str = "") -> bytes:
    """A minimal valid one-page PDF; empty text = a page with no text layer (like a scan)."""
    content = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%b\nendstream" % (len(content), content),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%b\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def _docx() -> bytes:
    document = docx.Document()
    document.add_paragraph("Markets are conversations.")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Belief"
    table.rows[0].cells[1].text = "Prices are arguments"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _zip(entries: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in entries.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def _persona(client: TestClient, name: str = "Analyst") -> str:
    response = client.post(f"{API}/personas", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _upload(client: TestClient, persona_id: str, filename: str, data: bytes) -> Any:
    return client.post(f"{API}/personas/{persona_id}/documents", files={"file": (filename, data)})


def _documents(client: TestClient, persona_id: str) -> list[dict[str, Any]]:
    response = client.get(f"{API}/personas/{persona_id}/documents")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _stored_files(persona_id: str) -> list[Path]:
    folder = get_settings().uploads_dir / persona_id
    return sorted(folder.iterdir()) if folder.exists() else []


@pytest.mark.parametrize(
    ("filename", "data"),
    [
        ("essay.txt", ESSAY.encode()),
        ("notes.md", ("# Notes\n\n" + ESSAY).encode("utf-8-sig")),
        ("legacy.txt", "Café thinking, naïve models.".encode("cp1252")),
        ("utf16.txt", ESSAY.encode("utf-16")),
        ("essay.docx", _docx()),
        ("essay.pdf", _pdf("Markets are conversations.")),
    ],
)
def test_supported_files_become_ready_and_indexed(
    client: TestClient, filename: str, data: bytes
) -> None:
    persona_id = _persona(client)

    response = _upload(client, persona_id, filename, data)

    assert response.status_code == 202, response.text
    accepted = response.json()
    assert (accepted["status"], accepted["filename"]) == ("pending", filename)
    [document] = _documents(client, persona_id)  # TestClient runs the background task inline
    assert document["status"] == "ready", document["error"]
    assert document["chunk_count"] >= 1
    assert get_vector_store().count(document_id=document["id"]) == document["chunk_count"]
    assert get_vector_store().count(persona_id=persona_id) == document["chunk_count"]
    assert [path.name for path in _stored_files(persona_id)] == [
        f"{document['id']}.{document['ext']}"
    ]


def test_client_path_in_filename_is_stripped(client: TestClient) -> None:
    persona_id = _persona(client)

    response = _upload(client, persona_id, "..\\..\\secrets/evil.txt", ESSAY.encode())

    assert response.status_code == 202
    assert response.json()["filename"] == "evil.txt"
    assert len(_stored_files(persona_id)) == 1


def test_scanned_pdf_fails_with_clear_reason(client: TestClient) -> None:
    persona_id = _persona(client)
    _upload(client, persona_id, "scan.pdf", _pdf())

    [document] = _documents(client, persona_id)

    assert document["status"] == "failed"
    assert "OCR" in document["error"]
    assert get_vector_store().count(persona_id=persona_id) == 0


def test_corrupt_pdf_fails_without_crashing(client: TestClient) -> None:
    persona_id = _persona(client)
    _upload(client, persona_id, "broken.pdf", b"%PDF-1.7\n this is not really a pdf")

    [document] = _documents(client, persona_id)

    assert document["status"] == "failed"
    assert "PDF" in document["error"]


def test_embedding_model_failure_marks_document_failed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def offline(_: Embedder) -> None:
        raise OSError("no network")

    monkeypatch.setattr(Embedder, "_load_model", offline)
    persona_id = _persona(client)
    _upload(client, persona_id, "essay.txt", ESSAY.encode())

    [document] = _documents(client, persona_id)

    assert document["status"] == "failed"
    assert "embedding model" in document["error"]


@pytest.mark.parametrize(
    ("filename", "data"),
    [
        ("program.exe", b"MZ\x90\x00"),
        ("noext", ESSAY.encode()),
        ("fake.pdf", ESSAY.encode()),
        ("fake.docx", ESSAY.encode()),
        ("archive.docx", _zip({"readme.txt": "hi"})),
        ("binary.txt", b"text\x00\x01\x02 with NUL bytes"),
    ],
)
def test_wrong_or_spoofed_types_are_415_and_nothing_is_kept(
    client: TestClient, filename: str, data: bytes
) -> None:
    persona_id = _persona(client)

    response = _upload(client, persona_id, filename, data)

    assert response.status_code == 415, response.text
    assert response.json()["error"]["code"] == "UNSUPPORTED_MEDIA_TYPE"
    assert _documents(client, persona_id) == []
    assert _stored_files(persona_id) == []


def test_empty_and_oversized_files_are_rejected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    persona_id = _persona(client)

    empty = _upload(client, persona_id, "empty.txt", b"")
    assert empty.status_code == 422

    monkeypatch.setenv("MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    too_big = _upload(client, persona_id, "big.txt", b"a" * (1024 * 1024 + 1))
    assert too_big.status_code == 413
    assert too_big.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"

    assert _documents(client, persona_id) == []
    assert _stored_files(persona_id) == []


def test_duplicate_within_persona_is_409_but_other_personas_may_share(client: TestClient) -> None:
    first = _persona(client, "First")
    second = _persona(client, "Second")
    original = _upload(client, first, "essay.txt", ESSAY.encode()).json()

    duplicate = _upload(client, first, "renamed.txt", ESSAY.encode())

    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["details"][0]["document_id"] == original["id"]
    assert len(_stored_files(first)) == 1
    assert _upload(client, second, "essay.txt", ESSAY.encode()).status_code == 202


def test_upload_to_unknown_persona_is_404(client: TestClient) -> None:
    assert _upload(client, "missing", "essay.txt", ESSAY.encode()).status_code == 404
    assert client.get(f"{API}/personas/missing/documents").status_code == 404


def test_delete_document_removes_vectors_file_and_row(client: TestClient) -> None:
    persona_id = _persona(client)
    other_id = _persona(client, "Other")
    keep = _upload(client, persona_id, "keep.txt", b"Keep this one.").json()
    drop = _upload(client, persona_id, "drop.txt", ESSAY.encode()).json()
    url = f"{API}/personas/{persona_id}/documents/{drop['id']}"

    assert client.delete(f"{API}/personas/{other_id}/documents/{drop['id']}").status_code == 404
    assert client.delete(url).status_code == 204

    assert [d["id"] for d in _documents(client, persona_id)] == [keep["id"]]
    assert get_vector_store().count(document_id=drop["id"]) == 0
    assert get_vector_store().count(document_id=keep["id"]) == 1
    assert [p.stem for p in _stored_files(persona_id)] == [keep["id"]]
    assert client.delete(url).status_code == 404


def test_deletes_are_refused_while_a_document_is_ingesting(client: TestClient) -> None:
    persona_id = _persona(client)
    document = _upload(client, persona_id, "essay.txt", ESSAY.encode()).json()
    ingestion._running[document["id"]] = persona_id  # simulate an ingestion in progress
    try:
        doc_delete = client.delete(f"{API}/personas/{persona_id}/documents/{document['id']}")
        persona_delete = client.delete(f"{API}/personas/{persona_id}")
    finally:
        ingestion._running.clear()

    assert (doc_delete.status_code, persona_delete.status_code) == (409, 409)
    assert get_vector_store().count(persona_id=persona_id) == 1
    assert client.delete(f"{API}/personas/{persona_id}").status_code == 204


def test_delete_persona_removes_documents_vectors_and_uploads(client: TestClient) -> None:
    persona_id = _persona(client)
    other_id = _persona(client, "Other")
    _upload(client, persona_id, "essay.txt", ESSAY.encode())
    _upload(client, other_id, "essay.txt", ESSAY.encode())

    assert client.delete(f"{API}/personas/{persona_id}").status_code == 204

    assert get_vector_store().count(persona_id=persona_id) == 0
    assert get_vector_store().count(persona_id=other_id) == 1
    assert not (get_settings().uploads_dir / persona_id).exists()
    assert len(_documents(client, other_id)) == 1


def test_startup_refuses_a_collection_with_a_different_vector_size(app: FastAPI) -> None:
    settings = get_settings()
    settings.qdrant_path.mkdir(parents=True, exist_ok=True)
    seeded = QdrantClient(path=str(settings.qdrant_path))
    seeded.create_collection(
        settings.qdrant_collection,
        vectors_config=models.VectorParams(size=8, distance=models.Distance.COSINE),
    )
    seeded.close()

    with pytest.raises(RuntimeError, match="Re-index"), TestClient(app):
        pass
