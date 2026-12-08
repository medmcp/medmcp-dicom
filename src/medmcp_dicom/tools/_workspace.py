"""Where the stack may write side files the agent can read, and what scans must skip.

A stack container gets one bind mount from the core, the workspace (``-v <ws>:<ws>``),
and no environment; a host-native install inherits ``MEDMCP_WORKSPACE`` from the core
instead. A file written anywhere else in a container is invisible to the agent and lost
when the container ends. Same detection as medmcp-cohort's and medmcp-freesurfer's.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path

#: Folder of MedMCP side files (indices, tables) inside a dataset or the workspace.
MEDMCP_DIR = ".medmcp"

# Mount points that are never the workspace: the container's own filesystem, the
# kernel's pseudo-filesystems, and what the runtime injects.
_SYSTEM_MOUNT_PREFIXES: tuple[str, ...] = (
    "/proc",
    "/sys",
    "/dev",
    "/etc",
    "/usr",
    "/lib",
    "/lib64",
    "/bin",
    "/sbin",
    "/run",
    "/var/run",
    "/app",
    "/opt",
)
_PSEUDO_FS: frozenset[str] = frozenset(
    {"proc", "sysfs", "devpts", "mqueue", "cgroup", "cgroup2", "overlay", "devtmpfs", "nsfs"}
)
#: Docker creates this file in every container; outside one, mounts are the host's.
CONTAINER_MARKER = Path("/.dockerenv")


def _unescape_mount(path: str) -> str:
    r"""Undo mountinfo's octal escaping (``\040`` for a space, etc.)."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), path)


def detect_workspace_mount(mountinfo: Path = Path("/proc/self/mountinfo")) -> Path | None:
    """The single top-level non-system directory mount of a container, else None."""
    try:
        lines = mountinfo.read_text().splitlines()
    except OSError:
        return None
    candidates: list[str] = []
    for line in lines:
        left, sep, right = line.partition(" - ")
        if not sep:
            continue
        fields = left.split()
        fstype = right.split()[0] if right.split() else ""
        if len(fields) < 5 or fstype in _PSEUDO_FS:
            continue
        mount_point = _unescape_mount(fields[4])
        if mount_point == "/" or any(
            mount_point == p or mount_point.startswith(p + "/") for p in _SYSTEM_MOUNT_PREFIXES
        ):
            continue
        if not Path(mount_point).is_dir():
            continue
        candidates.append(mount_point.rstrip("/"))
    top = sorted(
        {c for c in candidates if not any(c != o and c.startswith(o + "/") for o in candidates)}
    )
    return Path(top[0]) if len(top) == 1 else None


def in_container() -> bool:
    """True inside a Docker container."""
    return CONTAINER_MARKER.exists()


def workspace_root() -> Path | None:
    """``MEDMCP_WORKSPACE`` if set, else the container's workspace mount, else None."""
    env = os.environ.get("MEDMCP_WORKSPACE", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return detect_workspace_mount() if in_container() else None


def walk_data(root: Path | str) -> Iterator[tuple[str, list[str], list[str]]]:
    """``os.walk`` that skips ``.medmcp`` folders (MedMCP's own side files, not data)."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != MEDMCP_DIR]
        yield dirpath, dirnames, filenames


def is_side_file(path: Path, root: Path) -> bool:
    """True for a file under a ``.medmcp`` folder below ``root``."""
    try:
        return MEDMCP_DIR in path.relative_to(root).parts
    except ValueError:
        return False
