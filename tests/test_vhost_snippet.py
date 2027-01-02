"""Tests for vhost.snippet.conf validation (depp/vhost.py)."""

import pytest

from depp.vhost import (
    VhostSnippetError,
    read_vhost_snippet,
    unlimited_proxy_passes,
)

GOOD = """\
<LocationMatch "^/manage(/|$)">
    Require ip 192.0.2.0/24 2001:db8::/32
</LocationMatch>
Protocols http/1.1
ProxyPass /ws ${DEPP_POD_URL}/ws upgrade=websocket
"""


def test_plain_snippet_is_accepted(tmp_path):
    snippet = tmp_path / "vhost.snippet.conf"
    snippet.write_text(GOOD)

    assert read_vhost_snippet(snippet) == GOOD


def test_comments_mentioning_a_vhost_are_fine(tmp_path):
    """Apache ignores comment lines, so the validator must too."""
    snippet = tmp_path / "vhost.snippet.conf"
    snippet.write_text("# spliced into <VirtualHost *:443> by depp\n" + GOOD)

    read_vhost_snippet(snippet)


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        ("", "empty"),
        ("   \n\n", "empty"),
        ("<VirtualHost *:443>\n</VirtualHost>\n", "VirtualHost"),
        ("Protocols h2\n</virtualhost>\n", "VirtualHost"),
        ("< MDomainSet x>\n", "MDomainSet"),
        ("Header set X-Test ok\0\n", "NUL"),
        # Apache would only warn, and use the text as it stands there.
        ("Header set X-App ${DEPP_APP}\n", "names DEPP_APP, .* only DEPP_POD_URL"),
        ('Define DEPP_PROXY_PARAM "max=5"\n', "names DEPP_PROXY_PARAM,"),
        ('ProxyPass "/" "${DEPP_POD_URL}/" max=5\n', "Define DEPP_PROXY_PARAMS"),
        ("  proxypass / http://127.0.0.1:8100/\n", "Define DEPP_PROXY_PARAMS"),
        ("ProxyPass / balancer://app/\n", "depp itself sends / to the pod"),
        # depp's own ProxyPass uses it, after the project's lines.
        ("Define DEPP_POD_URL http://127.0.0.1:9000\n", "sets DEPP_POD_URL"),
        ("UnDefine DEPP_POD_URL\n", "sets DEPP_POD_URL"),
    ],
)
def test_bad_snippets_are_rejected(tmp_path, contents, message):
    snippet = tmp_path / "vhost.snippet.conf"
    snippet.write_text(contents)

    with pytest.raises(VhostSnippetError, match=message):
        read_vhost_snippet(snippet)


def test_non_utf8_snippet_is_rejected(tmp_path):
    snippet = tmp_path / "vhost.snippet.conf"
    snippet.write_bytes(b"Header set X-Test \xff\n")

    with pytest.raises(VhostSnippetError, match="UTF-8"):
        read_vhost_snippet(snippet)


def test_directory_and_missing_file_are_rejected(tmp_path):
    with pytest.raises(VhostSnippetError, match="regular file"):
        read_vhost_snippet(tmp_path)
    with pytest.raises(VhostSnippetError, match="regular file"):
        read_vhost_snippet(tmp_path / "missing.conf")


@pytest.mark.parametrize(
    "line",
    [
        "ProxyPass /ws ${DEPP_POD_URL}/ws upgrade=websocket",
        "  proxypass /api ${DEPP_POD_URL}/api",
        "ProxyPassMatch ^/api/ ${DEPP_POD_URL}",
        "ProxyPass /api ${DEPP_POD_URL}/api smax=5 acquire=100",
        "ProxyPass /api ${DEPP_POD_URL}/api max=5",
        "ProxyPass /api ${DEPP_POD_URL}/api acquire=100",
        'Define DEPP_PROXY_PARAMS "max=5"',
    ],
)
def test_a_proxypass_without_a_limit_is_named(line):
    text = f"Protocols h2\n{line}\nLogLevel warn\n"

    assert unlimited_proxy_passes(text) == [line.strip()]


@pytest.mark.parametrize(
    "line",
    [
        "ProxyPass /ws ${DEPP_POD_URL}/ws upgrade=websocket max=5 acquire=100",
        "ProxyPass /ws ${DEPP_POD_URL}/ws \\\n    max=5 acquire=100",
        "ProxyPass /static !",
        "ProxyPass /api balancer://app/",
        "# ProxyPass /api ${DEPP_POD_URL}/api",
        'Define DEPP_PROXY_PARAMS "max=5 acquire=100"',
        "ProxyPassReverse / ${DEPP_POD_URL}/",
    ],
)
def test_a_proxypass_with_a_limit_or_without_an_address_is_fine(line):
    assert unlimited_proxy_passes(f"{line}\n") == []
