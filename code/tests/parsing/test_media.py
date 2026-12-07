import struct
import zlib

import pymupdf

from .helpers import parse_text_file


def png_bytes(w, h):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def test_png_size(tmp_path):
    pf = parse_text_file(tmp_path, "docs/arch.png", png_bytes(40, 30), binary=True)
    assert pf.meta["width"] == 40 and pf.meta["height"] == 30 and pf.meta["needs_vlm"]
    assert "40x30" in pf.chunks[0].text


def test_svg_labels_and_xxe(tmp_path):
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><title>System</title>'
           '<text>Browser</text><text>API Gateway</text><g><text><tspan>Database</tspan></text></g></svg>')
    pf = parse_text_file(tmp_path, "docs/arch.svg", svg)
    t = pf.chunks[0].text
    assert "Browser" in t and "API Gateway" in t and "Database" in t and pf.meta["needs_vlm"] is False
    evil = '<?xml version="1.0"?><!DOCTYPE s [<!ENTITY a SYSTEM "file:///etc/passwd">]><svg><text>&a;</text></svg>'
    bad = parse_text_file(tmp_path, "docs/evil.svg", evil)
    assert bad.error and "root:" not in bad.chunks[0].text


def make_pdf(path, pages):
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text)
    doc.save(path)


def test_pdf_pages(tmp_path):
    p = tmp_path / "doc.pdf"
    make_pdf(p, ["Design overview of the order service", "", "Second page about the database schema"])
    pf = parse_text_file(tmp_path, "doc.pdf", p.read_bytes(), binary=True)
    assert pf.meta["pages"] == 3
    assert [(c.page, "order service" in c.text or "database schema" in c.text) for c in pf.chunks] == [(1, True), (3, True)]
    assert pf.chunks[0].start_line is None and pf.chunks[0].title == "doc.pdf p.1"


def test_corrupt_pdf_is_contained(tmp_path):
    pf = parse_text_file(tmp_path, "bad.pdf", b"%PDF-1.4 garbage", binary=True)
    assert pf.error and pf.chunks == []
