"""altium_docs.py: documentation snapshots (synthetic pages, no network)."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # conftest.py

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / ".agents/skills/altium-release-review/scripts/altium_docs.py"
)
_spec = importlib.util.spec_from_file_location("altium_docs", SCRIPT)
assert _spec and _spec.loader
docs = importlib.util.module_from_spec(_spec)
sys.modules["altium_docs"] = docs
_spec.loader.exec_module(docs)

FILES = "https://files.example.com/sites/default/files"


def page(body: str, title: str = "Sample Page", updated: str = "May 1, 2030") -> str:
    """A documentation page with the site's furniture around the body."""
    return f"""<!DOCTYPE html><html><head><title>{title} | Docs</title>
<style>.x{{color:red}}</style></head><body>
<nav>MENUWORD</nav><div class="cookie">COOKIEWORD</div>
<div id="block-altium-doc-main-page-content" class="block">
 <div class="l-main-content">
  <div class="l-main-content__head"><h1>{title}</h1>
   <div class="l-main-content__date"><b>Updated: {updated}</b></div></div>
  <div class="b-summary"><div data-summary-text>SUMMARYWORD</div>
   <button type="button" class="b-summary__toggle"><span>READFULL</span></button>
   <div class="b-summary__ai"><span>GODEEPER</span><span>
     <a class="b-summary__ai-link" href="https://ai.example.com">BOT</a></span></div></div>
  <div class="l-main-content__body">{body}</div>
  <div class="node_view"><ul><li><a href="/documentation/node/42/printable/print">
   PRINTWORD</a></li></ul></div>
 </div></div><footer>FOOTERWORD</footer></body></html>"""


def convert(body: str) -> str:
    source = page(body)
    result = docs.convert_page(source, docs.DOCS + "sample")
    assert result.meta["missing_words"] == 0, result.meta["warnings"]
    return result.markdown


def test_furniture_is_dropped_and_facts_are_read():
    result = docs.convert_page(page("<p>Body text</p>"), docs.DOCS + "sample")
    for word in "MENU COOKIE FOOTER PRINT READFULL GODEEPER BOT".split():
        assert word not in result.markdown
    assert "SUMMARYWORD" in result.markdown and "Body text" in result.markdown
    assert result.markdown.startswith("---\ntitle: Sample Page\nurl: https://")
    assert result.meta["updated"] == "May 1, 2030"
    assert result.meta["node"] == "42"
    assert result.meta["title"] == "Sample Page"


def test_headings_keep_anchors_and_paragraphs_are_one_line():
    text = convert(
        '<h2><a id="part_one" name="part-one"></a>Part&nbsp;One</h2>'
        "<p>Set the <strong>Text </strong>field\n of <em>Properties</em>, "
        "see <code>*.LdrDoc</code> and <code><strong>Ctrl+X</strong></code>.</p>"
    )
    assert "\n## Part One {#part_one}\n" in text
    assert "\nSet the **Text** field of *Properties*, see `*.LdrDoc` and `Ctrl+X`.\n" in text


def test_nested_lists():
    text = convert(
        "<ul><li><p>One</p><ol><li>First</li><li>Second<ul><li>Deep</li></ul></li></ol>"
        "</li><li><p>Two</p><p>More</p></li></ul>"
    )
    assert "- One\n  1. First\n  2. Second\n     - Deep\n- Two\n\n  More" in text


def test_list_items_without_end_tags():
    text = convert("<ul><li>One<li>Two<ul><li>Deep</ul><li>Three</ul><p>After</p>")
    assert "- One\n- Two\n  - Deep\n- Three\n\nAfter" in text


def test_data_table_with_header_spans_and_lists():
    text = convert(
        "<table><thead><tr><th>Option</th><th>Meaning</th></tr></thead><tbody>"
        '<tr><td rowspan="2">Mode</td><td><p>One of:</p><ul><li>A|B</li><li>C</li></ul>'
        '</td></tr><tr><td>Second</td></tr><tr><td colspan="2">Wide</td></tr>'
        "</tbody></table>"
    )
    assert "| Option | Meaning |\n| --- | --- |\n" in text
    assert "| Mode | One of:<br>- A\\|B<br>- C |\n" in text
    assert "| <!-- as above --> | Second |\n| Wide |  |" in text


def test_table_without_header_and_without_end_tags():
    text = convert("<table><tr><td>a<td>b<tr><td>c<td>d</table>")
    assert "|  |  |\n| --- | --- |\n| a | b |\n| c | d |" in text


def test_table_holding_a_table_is_laid_out_as_blocks():
    text = convert(
        "<table><tr><td>Left</td><td><table><tr><td>k</td><td>v</td></tr></table>"
        "</td></tr></table>"
    )
    assert "Left" in text and "| k | v |" in text


def test_collapsed_section_is_kept_whole():
    text = convert(
        "<h2>Settings</h2><div class='collapse'></div>"
        '<details class="b-collapsed-block collapsed" id="more_options">'
        '<summary aria-expanded="false"><a>More Options</a><div></div></summary>'
        "<div><p>Hidden intro</p><ul><li><strong>Snap</strong> - on</li></ul>"
        "<details><summary>Inner</summary><p>Innermost</p></details></div></details>"
    )
    assert "### More Options {#more_options} <!-- collapsible -->" in text
    assert "Hidden intro" in text and "- **Snap** - on" in text
    assert "#### Inner <!-- collapsible -->\n\nInnermost" in text


def test_tabs_popups_and_hidden_text_are_kept():
    text = convert(
        '<div class="tab-pane" style="display:none"><p>Second tab</p></div>'
        '<div class="modal fade" aria-hidden="true"><p>Popup text</p></div>'
        "<select><option>Alpha</option><option>Beta</option></select>"
    )
    for part in ("Second tab", "Popup text", "Alpha", "Beta"):
        assert part in text


def test_sliders_number_images_and_their_texts():
    control = (
        '<a class="Next" onclick="f()">NEXTSIGN</a><noscript class="Counter">1</noscript>'
        '<div class="blobs"><s>Javascript</s> ID: <b>X</b></div>'
    )
    text = convert(
        '<table class="SlidesTable"><tr><td><div class="Container">'
        f'<div class="First X"><img src="{FILES}/a.webp"></div>'
        f'<div class="Overlay X"><img alt="B view" src="{FILES}/b.webp"></div>{control}'
        '</div></td></tr><tr><td><div class="FirstText XX"><p>Text A</p></div>'
        '<div class="OverlayText XX"><p>Text B</p></div></td></tr></table>'
        '<div class="media-slider"><div class="media-slider__main">'
        '<div class="media-slider__slide"><p>Slide one</p></div>'
        '<div class="media-slider__slide"><p>Slide two</p></div></div></div>'
    )
    assert f"<!-- slide 2 -->\n![B view]({FILES}/b.webp)" in text
    assert "<!-- text of slide 1 -->\nText A" in text
    assert "<!-- text of slide 2 -->\nText B" in text
    assert "<!-- slide 2 -->\nSlide two" in text
    assert "Javascript" not in text and "NEXTSIGN" not in text


def test_notes_images_captions_links_and_media():
    text = convert(
        '<div class="messages info"><ul><li>Take care</li></ul></div>'
        f'<p><a class="fancybox" href="{FILES}/x.webp?s1"><img alt="A panel" '
        f'title="A panel" src="{FILES}/x.webp?s1"></a><br>'
        '<span class="caption">The <em>panel</em></span></p>'
        '<p>See <a href="/documentation/other#part">the other page</a>.</p>'
        f'<video controls><source src="{FILES}/v.mp4"></video>'
    )
    assert "> <!-- note box: info -->\n> - Take care" in text
    assert f"![A panel]({FILES}/x.webp)\nThe *panel*" in text
    assert "[the other page](/documentation/other#part)" in text
    assert f"<!-- video: {FILES}/v.mp4 -->" in text


def test_code_block_keeps_lines():
    text = convert(
        '<pre><code class="language-pascal">Begin\n  X := A &lt; B;<br>End;</code></pre>'
    )
    assert "```pascal\nBegin\n  X := A < B;\nEnd;\n```" in text


def test_content_from_elsewhere_is_reported():
    body = (
        '<iframe src="https://apps.example.com/list"></iframe>'
        '<iframe src="https://www.youtube.com/embed/1"></iframe>'
        '<div data-big-pipe-placeholder-id="x"></div>'
        "<script>$.get('/more', show)</script><p>[[include:shared_options]]</p>"
    )
    warnings = " / ".join(docs.convert_page(page(body), "sample").meta["warnings"])
    assert "embedded content not included: https://apps.example.com/list" in warnings
    assert "youtube" not in warnings
    assert "loaded by script" in warnings and "requests more content" in warnings
    assert "unexpanded include" in warnings and "very short page" in warnings


def test_tags_that_are_not_html():
    body = (
        "<p>Shows '<user> made changes'</p>"
        '<acimage><riattachment rifilename="map.jpg"></riattachment></acimage>'
    )
    result = docs.convert_page(page(body), "sample")
    assert "Shows '<user> made changes'" in result.markdown
    assert "<!-- unrendered: map.jpg -->" in result.markdown
    assert any("unrendered wiki" in w for w in result.meta["warnings"])


def test_only_beta_content_is_marked():
    text = convert(
        '<div class="conditional_box conditional_box_beta_user"><p>Preview</p></div>'
        '<div class="conditional_box conditional_box_anonymous"><p>Open</p></div>'
    )
    assert "<!-- shown only to: beta_user -->\n\nPreview" in text
    assert text.count("shown only to") == 1


def test_check_words_sees_a_loss():
    source = page("<p>alpha beta beta gam<span></span>ma</p>")
    markdown = docs.convert_page(source, "sample").markdown
    assert docs.check_words(source, markdown)[1] == {}
    lossy = markdown.replace("beta gamma", "gamma")
    assert docs.check_words(source, lossy)[1] == {"beta": 1}


def test_robots_wildcards_end_marks_and_precedence():
    robots = docs.Robots(
        "User-agent: other\nDisallow: /\n\n"
        "User-agent: *\nCrawl-delay: 2\nDisallow: */node/*\nDisallow: */printable/print\n"
        "Disallow: */files/\nAllow: */files/*.png\nAllow: */old$\nDisallow: */old\n"
        "Disallow: *?q=search/  # comment\n"
    )
    base = "https://www.example.com"
    assert robots.delay == 2
    assert robots.allowed(base + "/documentation/tool/page")
    assert not robots.allowed(base + "/documentation/node/1/printable/print")
    assert not robots.allowed(base + "/x/files/a.pdf")
    assert robots.allowed(base + "/x/files/a.png")
    assert robots.allowed(base + "/docs/old")
    assert not robots.allowed(base + "/docs/old/page")
    assert not robots.allowed(base + "/a?q=search/b")


def test_answers_are_classified():
    def reason(status, **headers):
        return docs.classify(docs.Answer(status, "u", headers=headers))

    assert reason(200) == ""
    assert reason(200, **{"x-amzn-waf-action": "challenge"}).startswith("challenge")
    assert reason(202).startswith("challenge")
    assert docs.Answer(403, "u", reason=reason(403)).refused
    assert docs.Answer(429, "u", reason=reason(429)).refused
    assert not docs.Answer(404, "u", reason=reason(404)).refused
    assert docs.retry_after("30") == 30
    assert docs.retry_after("Wed, 01 Jan 2020 00:00:00 GMT") == 0
    assert docs.retry_after("") == 0


def test_sitemap_and_languages():
    body = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://www.altium.com/documentation/tool/a</loc><lastmod>2030-01-02</lastmod>
</url><url><loc>https://www.altium.com/jp/documentation/tool/a</loc></url></urlset>"""
    entries = docs.parse_sitemap(body)
    assert [e[0] for e in entries] == ["url", "url"]
    assert docs.english({e[1]: e[2] for e in entries}) == {"tool/a": "2030-01-02"}


def test_file_paths_are_safe():
    assert docs.file_path("tool/part/page") == Path("tool/part/page")
    assert ".." not in docs.file_path("../../x").parts
    assert docs.file_path("a/con").name != "con"
    assert ":" not in str(docs.file_path("a/b:c"))
    assert len(docs.file_path("a/" + "x" * 300).name) <= 100


class FakeClient:
    """Answers from a dict; anything else is a 404. Counts the requests."""

    answers: dict = {}
    listed: list = []
    asked: list = []

    def __init__(self, delay: float = 0) -> None:
        self.wait_extra = 0.0

    def get(self, url: str):
        path = docs.url_path(url)
        FakeClient.asked.append(path)
        found = self.answers.get(path, 404)
        status = found if isinstance(found, int) else 200
        body = b"" if isinstance(found, int) else found.encode("utf-8")
        answer = docs.Answer(status, url, body, {"content-type": "text/html"})
        answer.reason = docs.classify(answer)
        return answer


@pytest.fixture
def site(monkeypatch):
    def set_site(answers: dict, listed: list | None = None) -> None:
        FakeClient.answers = answers
        FakeClient.listed = list(answers) if listed is None else listed
        FakeClient.asked = []

    monkeypatch.setattr(docs, "Client", FakeClient)
    monkeypatch.setattr(
        docs,
        "sitemap_urls",
        lambda client, names: {docs.DOCS + p: "2030-01-01" for p in FakeClient.listed},
    )
    return set_site


def run(root: Path, *args: str) -> int:
    return docs.main(["--root", str(root), *args])


def test_fetch_resumes_and_records_what_is_unavailable(site, tmp_path):
    site({"t/a": page("<p>A</p>"), "t/b": 403, "t/c": 500, "u/d": page("<p>D</p>")})
    assert run(tmp_path, "fetch", "--path", "^t/", "--snapshot", "s1") == 0
    index = json.loads((tmp_path / "s1/index.json").read_text(encoding="utf-8"))
    assert list(index["pages"]) == ["t/a"]
    assert index["unavailable"]["t/b"]["reason"] == "refused (HTTP 403)"
    assert (tmp_path / "s1/pages/t/a.md").exists()
    assert (tmp_path / "s1/raw/t/a.html").exists()
    FakeClient.asked = []
    assert run(tmp_path, "fetch", "--topic", "all", "--snapshot", "s1") == 0
    assert FakeClient.asked == ["t/c", "u/d"]  # only the server error is retried


def test_fetch_stops_when_refused(site, tmp_path):
    site({f"t/{n}": 403 for n in range(9)})
    assert run(tmp_path, "fetch", "--topic", "all", "--snapshot", "s1") == 3
    assert len(FakeClient.asked) == docs.MAX_REFUSALS


def test_diff_tells_removed_from_not_fetched(site, tmp_path, capsys):
    old = {f"t/{n}": page(f"<p>Text {n}</p>") for n in ("same", "edit", "gone", "skip")}
    old["t/date"] = page("<p>Same</p>")
    old["t/image"] = page(f'<p>Pic <img src="{FILES}/a.webp?s1"></p>')
    site(old)
    run(tmp_path, "fetch", "--topic", "all", "--snapshot", "s1")
    new = dict(old, **{"t/edit": page("<p>Text changed</p>"), "t/new": page("<p>N</p>")})
    new["t/date"] = page("<p>Same</p>", updated="June 2, 2030")
    new["t/image"] = page(f'<p>Pic <img src="{FILES}/a.webp?s2"></p>')
    del new["t/gone"]
    site(new)
    run(tmp_path, "fetch", "--path", "^t/(same|edit|new|date|image)", "--snapshot", "s2")
    first, second = docs.Snapshot(tmp_path, "s1"), docs.Snapshot(tmp_path, "s2")
    assert docs.compare(first, second, lambda path: True) == {
        "added": ["t/new"],
        "removed": ["t/gone"],
        "changed": ["t/edit"],
        "images_only": ["t/image"],
        "date_only": ["t/date"],
        "not_fetched": ["t/skip"],
    }
    capsys.readouterr()
    assert run(tmp_path, "diff", "s1", "s2") == 0
    printed = capsys.readouterr().out
    assert "-Text edit\n+Text changed" in printed


def test_search_prints_page_heading_and_line(site, tmp_path, capsys):
    site({"t/a": page("<h2>Part</h2><h3>Sub</h3><p>The needle is here</p>")})
    run(tmp_path, "fetch", "--topic", "all", "--snapshot", "s1")
    capsys.readouterr()
    assert run(tmp_path, "search", "s1", "NEEDLE") == 0
    printed = capsys.readouterr().out
    assert "t/a  [Sample Page > Part > Sub]" in printed
    assert "The needle is here" in printed
    assert run(tmp_path, "search", "s1", "absent") == 1


def test_import_finds_the_page_by_node_or_url(site, tmp_path):
    site({"t/a": page("<p>Short</p>")})
    run(tmp_path, "fetch", "--topic", "all", "--snapshot", "s1")
    saved = tmp_path / "saved.html"
    saved.write_text(
        '<html><head><meta charset="utf-8"><link rel="canonical" '
        'href="https://www.altium.com/documentation/node/42/printable/print"></head>'
        '<body><div class="print-content"><h1>Sample Page</h1><p>Whole \u2013 text</p>'
        "</div></body></html>",
        encoding="utf-8",
    )
    with pytest.raises(SystemExit):
        run(tmp_path, "import-html", str(saved), "--snapshot", "s1")
    run(tmp_path, "import-html", str(saved), "--snapshot", "s1", "--force")
    text = (tmp_path / "s1/pages/t/a.md").read_text(encoding="utf-8")
    assert "Whole \u2013 text" in text
    url = "https://www.altium.com/documentation/t/b"
    run(tmp_path, "import-html", str(saved), "--snapshot", "s1", "--url", url)
    assert (tmp_path / "s1/pages/t/b.md").exists()


def test_snapshot_names_and_place_are_checked(tmp_path):
    for name in ("..", "a/b", ""):
        with pytest.raises(SystemExit):
            docs.Snapshot(tmp_path, name, create=True)
    with pytest.raises(SystemExit):
        docs.Snapshot(SCRIPT.parent, "s1", create=True)
