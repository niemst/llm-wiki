"""Decide which site files a build must write again, and delete the ones no build needs."""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
from pathlib import Path
from typing import Any, Optional

import markdown

from llmwiki import PACKAGE_ROOT


def package_digest(package_root: Path) -> str:
    digest = hashlib.sha256(markdown.__version__.encode())
    for module in sorted(package_root.rglob("*.py")):
        digest.update(module.read_bytes())
    return digest.hexdigest()


# Taken at import: an upgrade during a build must not mark pages of the old code as new.
RENDERER_DIGEST = package_digest(PACKAGE_ROOT)


def renderer_changed_ns(stamp_path: Path) -> int:
    """Return when the code that renders pages last changed, as an mtime in ns.

    The file holds a hash of the package and is written only when the hash
    differs, so its mtime survives builds with the same code. Pages older than
    it are rendered again, also when an earlier build stopped half-way.
    """
    if stamp_path.read_text(encoding="utf-8") != RENDERER_DIGEST:
        stamp_path.write_text(RENDERER_DIGEST, encoding="utf-8")
    return stamp_path.stat().st_mtime_ns


def session_html_path(out_dir: Path, source: Path, meta: dict[str, Any]) -> Path:
    project = str(meta.get("project") or source.parent.name)
    return out_dir / "sessions" / project / f"{source.stem}.html"


def unchanged_page_inodes(html_path: Path, source_mtime_ns: Optional[int], renderer_changed_ns: int) -> list[int]:
    """Return the inodes of a page and its siblings, or [] when it needs a render."""
    try:
        page, text, data = (html_path.with_suffix(s).stat() for s in (".html", ".txt", ".json"))
    except FileNotFoundError:
        return []
    if data.st_mtime_ns != source_mtime_ns or page.st_mtime_ns < renderer_changed_ns:
        return []
    return [page.st_ino, text.st_ino, data.st_ino]


def write_if_changed(path: Path, text: str) -> None:
    """Write a generated page only when its bytes differ from the file on disk.

    An unchanged file keeps its mtime. Setting the times again moves its ctime,
    which tells remove_stale_files that this build still needs it.
    """
    data = text.encode("utf-8")
    try:
        if path.read_bytes() == data:
            found = path.stat()
            os.utime(path, ns=(found.st_atime_ns, found.st_mtime_ns))
            return
    except FileNotFoundError:
        pass
    path.write_bytes(data)


def source_mtimes(root: Path) -> dict[Path, int]:
    mtimes: dict[Path, int] = {}
    for source in root.rglob("*.md"):
        with contextlib.suppress(FileNotFoundError):
            mtimes[source] = source.stat().st_mtime_ns
    return mtimes


def copy_changed_files(source_dir: Path, target_dir: Path, unchanged_inodes: set[int]) -> int:
    """Copy the files whose size or mtime differs. Return the number of copies."""
    copied = 0
    target_dir.mkdir(parents=True, exist_ok=True)
    for source in source_dir.rglob("*"):
        if not source.is_file():
            continue
        target = target_dir / source.relative_to(source_dir)
        with contextlib.suppress(FileNotFoundError):  # a sync can remove a source during the build
            wanted = source.stat()
            if target.exists():
                current = target.stat()
                if (current.st_size, current.st_mtime_ns) == (wanted.st_size, wanted.st_mtime_ns):
                    unchanged_inodes.add(current.st_ino)
                    continue
                target.unlink()  # a read-only copy cannot be written again
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            os.utime(target, ns=(wanted.st_atime_ns, wanted.st_mtime_ns))
            copied += 1
    return copied


def remove_stale_files(out_dir: Path, unchanged_inodes: set[int], build_started_ns: int) -> int:
    """Delete each file that this build did not write and did not find unchanged.

    Inodes, not paths: on a case-insensitive disk one file has more than one path.
    """
    removed = 0
    for root, _dirs, names in os.walk(out_dir, topdown=False):
        for name in names:
            path = os.path.join(root, name)
            found = os.lstat(path)
            if found.st_ino not in unchanged_inodes and found.st_ctime_ns < build_started_ns:
                os.unlink(path)
                removed += 1
        if Path(root) != out_dir and not os.listdir(root):
            os.rmdir(root)
    return removed
