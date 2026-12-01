"""Store identical renders once within a template builder's output set."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path


def save_unique_png(image, path: Path, paths_by_hash: dict[str, Path]) -> tuple[Path, str]:
    encoded = BytesIO()
    image.save(encoded, format="PNG")
    data = encoded.getvalue()
    digest = sha256(data).hexdigest()
    if digest not in paths_by_hash:
        path.write_bytes(data)
        paths_by_hash[digest] = path
    return paths_by_hash[digest], digest
