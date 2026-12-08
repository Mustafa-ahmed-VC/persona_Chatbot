"""Wipe ALL Persona Studio data: the SQLite database (personas, versions, documents, issues,
chats, notes), the uploaded files and the document vectors in Qdrant. The downloaded
embedding model (DATA_DIR/models) is kept so the next upload needs no download.

Stop the API and the Streamlit UI first. Run from the project root:
    uv run python scripts/wipe_data.py          (asks you to type WIPE)
    uv run python scripts/wipe_data.py --yes    (no question)
Then recreate the empty database:
    uv run alembic upgrade head
The Qdrant collection is recreated by the API on its next upload.
"""

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qdrant_client import QdrantClient  # noqa: E402

from app.core.config import get_settings  # noqa: E402

# Only these names inside DATA_DIR are ever deleted, whatever DATA_DIR points at.
DATA_FILES = ("app.db", "app.db-wal", "app.db-shm")
DATA_FOLDERS = ("uploads", "qdrant")


def _wipe_qdrant_server(url: str, api_key: str, collection: str) -> None:
    client = QdrantClient(url=url, api_key=api_key or None)
    try:
        deleted = client.collection_exists(collection) and client.delete_collection(collection)
    finally:
        client.close()
    print(f"Qdrant collection '{collection}' at {url}: {'deleted' if deleted else 'not found'}")


def main() -> int:
    settings = get_settings()
    data_dir = settings.data_dir
    targets = [data_dir / name for name in (*DATA_FILES, *DATA_FOLDERS)]
    print("This permanently deletes:")
    for target in targets:
        print(f"  {target}{' (missing)' if not target.exists() else ''}")
    if settings.qdrant_url:
        print(f"  Qdrant collection '{settings.qdrant_collection}' at {settings.qdrant_url}")
    if "--yes" not in sys.argv[1:] and input("Type WIPE to continue: ").strip() != "WIPE":
        print("Cancelled. Nothing was deleted.")
        return 1

    try:
        for target in targets:
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
    except PermissionError as exc:
        print(f"Couldn't delete {exc.filename}: it is in use. Stop the API and UI, then rerun.")
        return 1
    print("Local data deleted.")

    if settings.qdrant_url:  # embedded Qdrant lived in DATA_DIR/qdrant, deleted above
        try:
            _wipe_qdrant_server(
                settings.qdrant_url,
                settings.qdrant_api_key.get_secret_value(),
                settings.qdrant_collection,
            )
        except Exception as exc:  # report and exit non-zero; rerunning is safe
            print(f"Couldn't reach Qdrant ({type(exc).__name__}: {exc}). Rerun to retry.")
            return 1

    print("Done. Now run: uv run alembic upgrade head")
    return 0


if __name__ == "__main__":
    sys.exit(main())
