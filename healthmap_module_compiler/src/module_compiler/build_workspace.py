"""Build ownership and best-effort technical failure reporting."""
from pathlib import Path
import re
import traceback
import uuid


def create_build(builds_root: Path, build_id: str | None = None) -> Path:
    build_id = build_id or uuid.uuid4().hex
    if not re.fullmatch(r"[A-Za-z0-9_-]+", build_id):
        raise ValueError("Invalid build identifier")
    from .storage_coord import gate
    import json, time
    builds_root = Path(builds_root).absolute()
    with gate(builds_root):
        build_dir = builds_root / build_id
        build_dir.mkdir()  # Never reuse another attempt.
        (build_dir / 'build_storage.json').write_text(json.dumps(dict(owner='healthmap-module-compiler',
            schema=1,build_id=build_id,root=str(builds_root),created=time.time(),activity=time.time())))
    return build_dir


def record_failure(build_dir: Path, phase: str) -> None:
    """Called inside an exception handler; logging must never replace its error."""
    try:
        with (build_dir / "failure.log").open("a", encoding="utf-8") as log:
            log.write(f"\nBuild {build_dir.name}: {phase}\n")
            traceback.print_exc(file=log)
    except Exception:
        pass
