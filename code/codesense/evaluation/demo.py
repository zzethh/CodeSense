from __future__ import annotations

import zipfile
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent / "demo_repo"

FAKE_AWS_KEY = "AK" + "IAIOSFODNN7EXAMPLE"
FAKE_PASSWORD = "hunter2" + "hunter2!"

GENERATED_FILES = {
    "app/config.py": (
        '"""Application settings (demo values only)."""\n'
        "DEBUG = True\n"
        f'API_KEY = "{FAKE_AWS_KEY}"\n'
        f'ADMIN_PASSWORD = "{FAKE_PASSWORD}"\n'
        'DATABASE_PATH = "shop.db"\n'
    ),
}


def build_demo_zip(dest: Path) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(DEMO_DIR.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                z.write(p, f"mini-shop/{p.relative_to(DEMO_DIR).as_posix()}")
        for name, text in GENERATED_FILES.items():
            z.writestr(f"mini-shop/{name}", text)
    return dest
