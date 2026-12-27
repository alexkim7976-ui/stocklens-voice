"""P11: after a browser call, the visitor can keep the conversation as a text file. It is made in the page:
the server gets no request, stores nothing, and has no address to fetch it from. Written with the page."""
import re

import pytest

from tests.test_web_call import web  # noqa: F401


def page(web):  # noqa: F811
    return web.get("/call").text


def test_the_button_is_there_and_hidden_until_there_is_something(web):  # noqa: F811
    p = page(web)
    assert re.search(r'<button type="button" id="save" hidden>Save this conversation</button>', p)
    assert '$("save").hidden = !said.length' in p and 'id="saved" role="status"' in p


def test_it_is_made_in_the_page_and_sent_nowhere(web):  # noqa: F811
    p = page(web)
    i = p.index("function transcript()")
    code = p[i:p.index("function idle(")]
    assert "new Blob(" in code and "revokeObjectURL" in code
    for net in ("fetch(", "XMLHttpRequest", "sendBeacon", "localStorage", "innerHTML", "http"):
        assert net not in code, net
    assert set(re.findall(r'fetch\("([^"]+)"', p)) == {"/call/captions", "/call/token"}


def test_it_says_what_the_file_is(web):  # noqa: F811
    p = page(web)
    assert "Simulated market data. Information, not investment advice." in p
    assert "nothing is kept on the server" in p


@pytest.mark.parametrize("path", ["/call/transcript", "/call/save", "/call/captions.txt"])
def test_there_is_no_address_for_it_on_the_server(web, path):  # noqa: F811
    assert web.get(path).status_code == 404


def test_the_rules_of_the_page_did_not_get_looser(web):  # noqa: F811
    csp = web.get("/call").headers["content-security-policy"]
    assert "default-src 'none'" in csp and "unsafe" not in csp and "blob:" not in csp.split("media-src")[0]
