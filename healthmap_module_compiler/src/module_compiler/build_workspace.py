"""Build ownership and best-effort technical failure reporting."""
from pathlib import Path
import re
import traceback
import uuid


def create_build(builds_root: Path, build_id: str | None = None) -> Path:
    build_id = build_id or uuid.uuid4().hex
    if not re.fullmatch(r"[A-Za-z0-9_-]+", build_id):
        raise ValueError("Invalid build identifier")
    builds_root.mkdir(parents=True, exist_ok=True)
    build_dir = builds_root / build_id
    build_dir.mkdir()  # Never reuse or delete another attempt's directory.
    return build_dir


def record_failure(build_dir: Path, phase: str) -> None:
    """Called inside an exception handler; logging must never replace its error."""
    try:
        with (build_dir / "failure.log").open("a", encoding="utf-8") as log:
            log.write(f"\nBuild {build_dir.name}: {phase}\n")
            traceback.print_exc(file=log)
    except Exception:
        pass
