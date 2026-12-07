from .helpers import parse_text_file

MD = '''# Project

Intro text here.

## Architecture

![Architecture diagram](docs/arch.png)

<img src="docs/flow.svg" alt="Flow">
See [the API](docs/api.md) and [site](https://example.com) and [anchor](#top).

```python
# not a heading
x = 1
```

## Usage

Run it.
'''


def test_markdown_sections_and_refs(tmp_path):
    pf = parse_text_file(tmp_path, "README.md", MD)
    titles = [c.title for c in pf.chunks]
    assert titles == ["Project", "Project > Architecture", "Project > Usage"]
    arch = pf.chunks[1]
    assert (arch.start_line, arch.end_line) == (5, 16)
    assert "not a heading" in arch.text
    imgs = [(r.target, r.meta["alt"], r.meta["heading"], r.line) for r in pf.refs if r.kind == "image"]
    assert imgs == [("docs/arch.png", "Architecture diagram", "Project > Architecture", 7),
                    ("docs/flow.svg", "Flow", "Project > Architecture", 9)]
    assert [r.target for r in pf.refs if r.kind == "link"] == ["docs/api.md"]


def test_markdown_refs_resolve_relative_to_doc(tmp_path):
    pf = parse_text_file(tmp_path, "docs/guide.md", "# G\n\n![x](../img/a.png)\n![y](/img/b.png)\n![z](http://x/y.png)\n")
    got = {r.target: r.meta.get("external", False) for r in pf.refs if r.kind == "image"}
    assert got == {"img/a.png": False, "img/b.png": False, "http://x/y.png": True}


def test_rst_sections_and_image(tmp_path):
    rst = "Title\n=====\n\nText\n\nSub\n---\n\n.. image:: pics/a.png\n   :alt: A diagram\n"
    pf = parse_text_file(tmp_path, "doc/index.rst", rst)
    assert [c.title for c in pf.chunks] == ["Title", "Title > Sub"]
    r = next(r for r in pf.refs if r.kind == "image")
    assert (r.target, r.meta["alt"]) == ("doc/pics/a.png", "A diagram")


def test_config_and_plain_text(tmp_path):
    pf = parse_text_file(tmp_path, "config.yaml", "a: 1\nb: 2\n")
    assert pf.chunks[0].kind == "config" and (pf.chunks[0].start_line, pf.chunks[0].end_line) == (1, 2)
    pf = parse_text_file(tmp_path, "NOTES.txt", "hello\n")
    assert pf.chunks[0].kind == "text"
    big = parse_text_file(tmp_path, "big.json", "\n".join(f'"k{i}": "{"v" * 50}",' for i in range(500)))
    assert len(big.chunks) > 3 and big.chunks[1].start_line == big.chunks[0].end_line + 1


def test_empty_file(tmp_path):
    assert parse_text_file(tmp_path, "empty.md", "").chunks == []


def test_mkdocs_image_macro(tmp_path):
    md = ('# Parts\n\nIntro\n\n{{ image("part/part.png", "Part detail page") }}\n'
          '{{ image("x.png", base="sub", title="Titled") }}\n{{ image(var) }}\n```\n{{ image("in_fence.png", "no") }}\n```\n')
    pf = parse_text_file(tmp_path, "docs/docs/parts.md", md)
    got = [(r.target, r.meta["alt"], r.meta["macro"], r.line) for r in pf.refs if r.kind == "image"]
    assert got == [("part/part.png", "Part detail page", True, 5), ("sub/x.png", "Titled", True, 6)]
