"""The dev server: what makes it rebuild, what a failed build leaves, what it serves."""

import json
import sys
import threading
import urllib.request

import pytest

from uberwatch import serve


@pytest.fixture
def builder(tmp_path):
    b = serve.Builder("o/r", tmp_path, tmp_path / "repos.toml")
    (b.base / "raw").mkdir(parents=True)
    (b.base / "site").mkdir()
    (b.base / "site" / "index.html").write_text("<html><body><p>dashboard</p></body></html>")
    (b.base / "site" / "extra.css").write_text("p {}")
    return b


def test_the_signature_changes_when_fetched_data_or_config_changes(builder):
    before = builder.signature()
    (builder.base / "raw" / "meta.json").write_text("{}")
    after_data = builder.signature()
    builder.config_path.write_text("[defaults]\n")
    assert before != after_data != builder.signature()
    assert any(path.endswith("metrics.py") for path, _ in before)  # the package's own source


def test_a_failed_build_keeps_the_last_good_one_and_reports_why(builder):
    builder.command = [sys.executable, "-c", "pass"]
    builder.build("first")
    assert (builder.id, builder.error) == (1, None)

    builder.command = [sys.executable, "-c", "import sys; sys.exit('metrics.py is broken')"]
    builder.build("second")
    assert builder.id == 1 and "metrics.py is broken" in builder.error

    builder.command = [sys.executable, "-c", "pass"]
    builder.build("third")
    assert (builder.id, builder.error) == (2, None)


def test_the_page_is_served_with_the_reloader_and_the_build_state(builder):
    server = serve.make_server(builder, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        page = urllib.request.urlopen(url + "/").read().decode()
        assert "<p>dashboard</p>" in page and 'fetch("/__build"' in page
        assert page.index('fetch("/__build"') < page.index("</body>")
        assert json.loads(urllib.request.urlopen(url + "/__build").read()) == {"id": 0, "error": None}
        assert urllib.request.urlopen(url + "/extra.css").read() == b"p {}"
        assert "__build" not in (builder.base / "site" / "index.html").read_text()  # disk untouched
    finally:
        server.shutdown()
        server.server_close()
