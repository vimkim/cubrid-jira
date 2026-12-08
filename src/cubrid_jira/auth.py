"""Credential resolution for CUBRID JIRA reads and writes.

Resolution order (first hit wins):
    - ``org`` profile (jira.cubrid.org):
        1. CUBRID_JIRA_ORG_USER + CUBRID_JIRA_ORG_PASSWORD
        2. CUBRID_JIRA_USER + CUBRID_JIRA_PASSWORD
        3. ~/.netrc entry for jira.cubrid.org
    - ``com`` profile (jira.cubrid.com):
        1. CUBRID_JIRA_COM_USER + CUBRID_JIRA_COM_PASSWORD
        2. ~/.netrc entry for jira.cubrid.com
        3. CUBRID_JIRA_USER + CUBRID_JIRA_PASSWORD (only when
           CUBRID_JIRA_ALLOW_GLOBAL_ENV=1)
    - ``custom`` servers:
        1. CUBRID_JIRA_USER + CUBRID_JIRA_PASSWORD
        2. ~/.netrc entry for the host
"""

from __future__ import annotations

import functools
import netrc
import os
import sys
from urllib.parse import urlparse

from cubrid_jira.profiles import profile_for_server
from cubrid_jira.server import DEFAULT_SERVER


def _host_of(server: str) -> str:
    host = urlparse(server).hostname
    return host or "jira.cubrid.org"


def _netrc_creds(host: str) -> tuple[str, str] | None:
    try:
        nrc = netrc.netrc()
    except (FileNotFoundError, netrc.NetrcParseError):
        return None
    auth = nrc.authenticators(host)
    if auth:
        n_user, _, n_pw = auth
        if n_user and n_pw:
            return n_user, n_pw
    return None


@functools.lru_cache(maxsize=None)
def resolve_credentials_optional(
    server: str = DEFAULT_SERVER,
) -> tuple[str, str] | None:
    """Resolve credentials without exiting when none are configured.

    Memoized per process; tests reset via ``cache_clear()``.
    """
    profile = profile_for_server(server)
    host = _host_of(server)

    if profile.name == "com":
        user = os.environ.get("CUBRID_JIRA_COM_USER")
        pw = os.environ.get("CUBRID_JIRA_COM_PASSWORD")
        if user and pw:
            return user, pw
        nrc_creds = _netrc_creds(host)
        if nrc_creds is not None:
            return nrc_creds
        if os.environ.get("CUBRID_JIRA_ALLOW_GLOBAL_ENV") == "1":
            g_user = os.environ.get("CUBRID_JIRA_USER")
            g_pw = os.environ.get("CUBRID_JIRA_PASSWORD")
            if g_user and g_pw:
                return g_user, g_pw
        return None

    if profile.name == "org":
        user = os.environ.get("CUBRID_JIRA_ORG_USER")
        pw = os.environ.get("CUBRID_JIRA_ORG_PASSWORD")
        if user and pw:
            return user, pw

    user = os.environ.get("CUBRID_JIRA_USER")
    pw = os.environ.get("CUBRID_JIRA_PASSWORD")
    if user and pw:
        return user, pw

    return _netrc_creds(host)


def resolve_credentials(server: str = DEFAULT_SERVER) -> tuple[str, str]:
    creds = resolve_credentials_optional(server)
    if creds is not None:
        return creds

    profile = profile_for_server(server)
    host = _host_of(server)
    if profile.name == "com":
        env_hint = (
            "    export CUBRID_JIRA_COM_USER=<username>\n"
            "    export CUBRID_JIRA_COM_PASSWORD=<password>\n"
        )
    else:
        env_hint = (
            "    export CUBRID_JIRA_USER=<username>\n"
            "    export CUBRID_JIRA_PASSWORD=<password>\n"
        )
    print(
        "Error: No CUBRID JIRA credentials found.\n"
        "  Set environment variables:\n"
        f"{env_hint}"
        f"  OR add a ~/.netrc entry for {host}:\n"
        f"    machine {host}\n"
        "      login <username>\n"
        "      password <password>\n"
        "  (chmod 600 ~/.netrc)",
        file=sys.stderr,
    )
    sys.exit(1)


def mask_password(_: str) -> str:
    return "***"
