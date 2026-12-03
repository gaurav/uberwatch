"""The page template: every placeholder filled, and the logo embedded so the page stands alone."""

import re
from importlib import resources
from urllib.parse import unquote

from uberwatch.render import render_page


def test_the_logo_is_embedded_as_the_icon_and_in_the_header():
    page = render_page({"repo": "o/r"})
    logo = (resources.files("uberwatch") / "templates" / "logo.svg").read_text().strip()

    [href] = re.findall(r'<link rel="icon" type="image/svg\+xml" href="([^"]*)">', page)
    assert href.startswith("data:image/svg+xml,") and '"' not in href and " " not in href
    assert unquote(href.removeprefix("data:image/svg+xml,")) == logo
    assert f'<span class="logo" aria-hidden="true">{logo}</span>uberwatch' in page
    assert "{{" not in page
