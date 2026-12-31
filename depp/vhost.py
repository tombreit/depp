"""Validation of the optional per-project Apache snippet (vhost.snippet.conf).

Its text goes unchanged into depp's ``<VirtualHost *:443>``, so Apache itself
validates the directives (the provision playbook runs ``apachectl configtest``
before reloading). What is checked here is only what Apache would accept but
depp cannot mean: a snippet that opens its own vhost or managed domain would
silently sit outside the block it was meant to extend.
"""

import re
from pathlib import Path

# Case-insensitive, like Apache's own parser.
FORBIDDEN_SECTIONS = re.compile(r"<\s*/?\s*(VirtualHost|MDomainSet)\b", re.IGNORECASE)

# depp's variables, used or set. Apache only warns about an unknown one.
VARIABLE = re.compile(r"(?:\$\{|\bDefine\s+)(DEPP_\w+)", re.IGNORECASE)
VARIABLES = {"DEPP_BACKEND", "DEPP_PROXY_PARAMS"}

# depp's own line, and the address in it. Of two lines for the same address,
# Apache takes the first one's parameters and warns about the other's.
PROXY_PASS_ROOT = re.compile(
    r"""^\s*(?:ProxyPass\s+["']?/["']?\s|(?:Un)?Define\s+DEPP_BACKEND\b)""",
    re.IGNORECASE | re.M,
)

# Where a project sets a limit. `ProxyPass … !` proxies nothing, and the members
# of a balancer have limits of their own.
PROXY_PASS = re.compile(
    r"^\s*(?:ProxyPass(?:Match)?|Define\s+DEPP_PROXY_PARAMS)\s"
    r"(?!.*(?:\s!\s*$|balancer://)).*",
    re.IGNORECASE | re.M,
)


class VhostSnippetError(ValueError):
    """The vhost snippet cannot be installed as is."""


def read_vhost_snippet(path: Path) -> str:
    """The text of ``path``; raises VhostSnippetError if it cannot be used."""
    if not path.is_file():
        raise VhostSnippetError(f"{path} is not a regular file")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise VhostSnippetError(f"{path} is not valid UTF-8") from error
    if "\0" in text:
        raise VhostSnippetError(f"{path} contains a NUL byte")
    if not text.strip():
        raise VhostSnippetError(
            f"{path} is empty; delete the file if the project has no directives"
        )
    # Apache treats a line whose first non-blank character is # as a comment,
    # and a comment that mentions <VirtualHost> is a natural thing to write.
    directives = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    match = FORBIDDEN_SECTIONS.search(directives)
    if match:
        raise VhostSnippetError(
            f"{path} contains <{match.group(1)}>: the snippet is spliced inside "
            "depp's <VirtualHost *:443> and must not open or close one itself"
        )
    unknown = sorted(set(VARIABLE.findall(directives)) - VARIABLES)
    if unknown:
        raise VhostSnippetError(
            f"{path} names {', '.join(unknown)}, but depp defines only "
            f"{' and '.join(sorted(VARIABLES))}. Write the value itself"
        )
    if PROXY_PASS_ROOT.search(directives):
        raise VhostSnippetError(
            f"{path} contains a ProxyPass for / or sets DEPP_BACKEND, but depp itself "
            "sends / to the pod. Set only its parameters, such as: "
            'Define DEPP_PROXY_PARAMS "max=5 acquire=100" (see UPGRADING.md)'
        )
    return text


def unlimited_proxy_passes(text: str) -> list[str]:
    """The lines on a ProxyPass that let requests take all of Apache's threads.

    Without ``max``, nothing limits the requests at a time; without ``acquire``,
    those over the limit wait, and hold their threads, for as long as it takes.
    """
    return [
        " ".join(line.split())
        for line in PROXY_PASS.findall(text.replace("\\\n", " "))
        if not (re.search(r"\bmax=", line) and re.search(r"\bacquire=", line))
    ]
