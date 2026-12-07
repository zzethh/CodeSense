from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

_LICENSE_FILE_RE = re.compile(r"^(licen[sc]e|copying|unlicense)(\.[a-z]+)?$", re.I)

_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("AGPL-3.0", ("gnu affero general public license",)),
    ("LGPL-3.0", ("gnu lesser general public license", "version 3")),
    ("LGPL-2.1", ("gnu lesser general public license", "version 2.1")),
    ("GPL-3.0", ("gnu general public license", "version 3")),
    ("GPL-2.0", ("gnu general public license", "version 2")),
    ("Apache-2.0", ("apache license", "version 2.0")),
    ("MPL-2.0", ("mozilla public license", "2.0")),
    ("BSD-3-Clause", ("redistribution and use in source and binary forms", "neither the name")),
    ("BSD-2-Clause", ("redistribution and use in source and binary forms",)),
    ("MIT", ("permission is hereby granted, free of charge",)),
    ("ISC", ("permission to use, copy, modify, and/or distribute this software",)),
    ("Unlicense", ("this is free and unencumbered software",)),
]


def detect_license(root: Path) -> tuple[Optional[str], Optional[str]]:
    try:
        candidates = sorted(p for p in root.iterdir() if p.is_file() and not p.is_symlink()
                            and _LICENSE_FILE_RE.match(p.name))
    except OSError:
        return None, None
    for path in candidates:
        try:
            text = path.read_bytes()[:30_000].decode("utf-8", errors="ignore").lower()
        except OSError:
            continue
        text = re.sub(r"\s+", " ", text)
        for spdx, needles in _RULES:
            if all(n in text for n in needles):
                return spdx, path.name
        return "UNKNOWN", path.name
    return None, None
