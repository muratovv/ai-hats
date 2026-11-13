"""Place catalog bytes by a clone, or by a copy where the filesystem cannot."""

from __future__ import annotations

import ctypes
import os
import shutil
import sys
from pathlib import Path

CLONED = "cloned"
COPIED = "copied"

# MacOSX.sdk usr/include/copyfile.h. A directory is cloned with copyfile, not clonefile.
COPYFILE_CLONE = 1 << 24
COPYFILE_RECURSIVE = 1 << 15
# linux/fs.h FICLONE is _IOW(0x94, 9, int). An ioctl error falls back to a copy.
_FICLONE = 0x40049409


def place_file(source: Path, target: Path) -> str:
    """Clone one file onto ``target``. An unchanged regular file is left in place."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if _unchanged(source, target):
        return CLONED
    _clear(target)
    return _place_file(source, target)


def place_tree(source: Path, target: Path, *, _stack: frozenset[Path] = frozenset()) -> str:
    """Clone ``source`` onto ``target``. Returns ``cloned`` or ``copied``."""
    resolved = source.resolve()
    if resolved in _stack:
        # A link back into the tree being copied must not be followed.
        target.mkdir(parents=True, exist_ok=True)
        return CLONED
    stack = _stack | {resolved}
    target.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin" and not target.exists():
        if _copyfile_clone(source, target):
            _materialize_links(source, target, stack)
            return CLONED
        _discard(target)
    return _walk(source, target, stack)


def _copyfile_clone(source: Path, target: Path) -> bool:
    libc = _libc()
    libc.copyfile.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    libc.copyfile.restype = ctypes.c_int
    flags = COPYFILE_CLONE | COPYFILE_RECURSIVE
    return libc.copyfile(os.fsencode(source), os.fsencode(target), None, flags) == 0


def _libc() -> ctypes.CDLL:
    return ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)


def _discard(path: Path) -> None:
    """Drop a partial clone. A symlink left in place would be written through."""
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        path.unlink()  # safe-delete: ok a partial clone the walk replaces
        return
    if path.is_dir():
        shutil.rmtree(path)  # safe-delete: ok a partial clone the walk replaces


def _materialize_links(source: Path, target: Path, stack: frozenset[Path]) -> None:
    """copyfile clones a symlink as a symlink. The catalog must not keep one."""
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        here = Path(dirpath)
        dest_dir = target / here.relative_to(source)
        for name in list(dirnames):
            src = here / name
            if src.is_symlink():
                dirnames.remove(name)
                _replace_link(src, dest_dir / name, stack)
        for name in filenames:
            src = here / name
            if src.is_symlink():
                _replace_link(src, dest_dir / name, stack)


def _replace_link(src: Path, dst: Path, stack: frozenset[Path]) -> None:
    if dst.is_symlink() or (dst.exists() and not dst.is_dir()):
        dst.unlink()  # safe-delete: ok a link the catalog replaces with a regular file
    elif dst.is_dir():
        shutil.rmtree(dst)  # safe-delete: ok a directory standing where the catalog puts a file
    try:
        resolved = src.resolve(strict=True)
    except OSError:
        shutil.copy2(src, dst, follow_symlinks=True)
        return
    if resolved.is_dir():
        place_tree(resolved, dst, _stack=stack)
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not _clonefile(src, dst):
        shutil.copy2(src, dst, follow_symlinks=True)


def _walk(source: Path, target: Path, stack: frozenset[Path]) -> str:
    """Sync ``source`` onto ``target``. An unchanged file is left where it stands."""
    how = CLONED
    wanted_files: set[Path] = set()
    wanted_dirs: set[Path] = set()
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        here = Path(dirpath)
        dest_dir = target / here.relative_to(source)
        wanted_dirs.add(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        for name in list(dirnames):
            src = here / name
            if src.is_symlink():
                dirnames.remove(name)
                _replace_link(src, dest_dir / name, stack)
                _keep_placed(dest_dir / name, wanted_files, wanted_dirs)
        for name in sorted(filenames):
            src, dst = here / name, dest_dir / name
            wanted_files.add(dst)
            if _unchanged(src, dst):
                continue
            _clear(dst)
            if _place_file(src, dst) == COPIED:
                how = COPIED
    _drop_strays(target, wanted_files, wanted_dirs)
    return how


def _keep_placed(path: Path, files: set[Path], dirs: set[Path]) -> None:
    if path.is_symlink() or not path.exists():
        return
    if path.is_dir():
        dirs.add(path)
        for child in path.rglob("*"):
            if child.is_dir() and not child.is_symlink():
                dirs.add(child)
            elif child.is_file() and not child.is_symlink():
                files.add(child)
        return
    files.add(path)


def _unchanged(source: Path, target: Path) -> bool:
    if target.is_symlink() or not target.is_file():
        return False
    try:
        return target.read_bytes() == source.read_bytes()
    except OSError:
        return False


def _clear(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or path.is_file():
        path.unlink()  # safe-delete: ok a catalog file being replaced by a fresh clone
        return
    shutil.rmtree(path)  # safe-delete: ok a directory standing where the catalog puts a file


def _drop_strays(target: Path, files: set[Path], dirs: set[Path]) -> None:
    if not target.is_dir():
        return
    for stray in sorted(p for p in target.rglob("*") if p.is_file() or p.is_symlink()):
        if stray not in files:
            stray.unlink()  # safe-delete: ok a file the catalog no longer publishes
    for stray_dir in sorted(
        (p for p in target.rglob("*") if p.is_dir() and not p.is_symlink()), reverse=True
    ):
        if stray_dir not in dirs and not any(stray_dir.iterdir()):
            stray_dir.rmdir()  # safe-delete: ok an empty directory the catalog no longer publishes


def _place_file(source: Path, target: Path) -> str:
    if sys.platform == "darwin" and _clonefile(source, target):
        return CLONED
    if sys.platform != "darwin" and _ficlone(source, target):
        return CLONED
    shutil.copy2(source, target, follow_symlinks=True)
    return COPIED


def _clonefile(source: Path, target: Path) -> bool:
    libc = _libc()
    libc.clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
    libc.clonefile.restype = ctypes.c_int
    # flags 0 follows a symlink and clones the target as a regular file.
    return libc.clonefile(os.fsencode(source), os.fsencode(target), 0) == 0


def _ficlone(source: Path, target: Path) -> bool:
    import fcntl

    try:
        src_fd = os.open(source, os.O_RDONLY)
    except OSError:
        return False
    try:
        dst_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except OSError:
        os.close(src_fd)
        return False
    cloned = False
    try:
        fcntl.ioctl(dst_fd, _FICLONE, src_fd)
        cloned = True
    except OSError:
        cloned = False
    finally:
        os.close(src_fd)
        os.close(dst_fd)
    if not cloned:
        target.unlink(missing_ok=True)  # safe-delete: ok an empty file left by a failed clone
    return cloned
