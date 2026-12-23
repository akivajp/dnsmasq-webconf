#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Access control (BASIC authentication, CSRF and DNS rebinding protection).

Browsers send BASIC auth credentials automatically, so authentication alone
cannot prevent cross-site writes. Write endpoints therefore also verify
same-origin via the ``Origin`` header.

Without authentication, a website could also point its own domain name at this
server (DNS rebinding), which makes its pages same-origin. Checking the name in
the ``Host`` header prevents that.
"""

from __future__ import annotations

import functools
import hmac
import ipaddress
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit


class Credentials:
    """Holds BASIC authentication credentials."""

    def __init__(self, user: str, password: str) -> None:
        """Initialize the credentials.

        Args:
            user: User name.
            password: Password.
        """
        self.user = user
        self.password = password

    @classmethod
    def parse(cls, spec: str) -> 'Credentials':
        """Parse a string of the form ``user:password``.

        Args:
            spec: A string of the form ``user:password``.
                The password may contain ``:`` (split at the first ``:``).

        Returns:
            The parsed :class:`Credentials`.

        Raises:
            ValueError: If the format is invalid, or the user name or password is empty.
        """
        if ':' not in spec:
            raise ValueError('credentials must be in the form "user:password"')
        user, password = spec.split(':', 1)
        if not user or not password:
            raise ValueError('user name and password must not be empty')
        return cls(user, password)

    def verify(self, user: str | None, password: str | None) -> bool:
        """Verify whether the given credentials match.

        Uses :func:`hmac.compare_digest` to avoid timing attacks.

        Args:
            user: User name to verify.
            password: Password to verify.

        Returns:
            ``True`` if they match.
        """
        if user is None or password is None:
            return False
        # compare_digest rejects non-ASCII str, so compare as bytes.
        # Always evaluate both to avoid leaking information via short-circuiting.
        user_ok = hmac.compare_digest(user.encode('utf-8'), self.user.encode('utf-8'))
        password_ok = hmac.compare_digest(
            password.encode('utf-8'), self.password.encode('utf-8')
        )
        return user_ok and password_ok


def is_same_origin(origin: str | None, host: str | None) -> bool:
    """Determine whether the ``Origin`` header matches this host.

    Args:
        origin: Value of the ``Origin`` header. If ``None`` or empty, the request
            is treated as coming from a non-browser client (curl, etc.) and allowed.
        host: Value of the ``Host`` header.

    Returns:
        ``True`` if the request can be considered same-origin.
    """
    if not origin:
        # Browsers always send Origin on cross-origin writes, so when it is
        # missing, treat the request as CLI usage and let it through.
        return True
    if not host:
        return False
    # Extract "example.com:8080" from "https://example.com:8080" and compare
    return urlsplit(origin).netloc == host


def parse_host_name(host: str) -> str:
    """Extract the host name from a ``Host`` header value or an option value.

    Args:
        host: Host name or IP address, optionally with a port
            (``example.com:8080``, ``[::1]:8080``).

    Returns:
        The name in lower case, without the port and a trailing dot.

    Raises:
        ValueError: If it is not of that form (e.g. a URL).
    """
    # Anything that would end the host part of a URL makes the value ambiguous
    if any(char in host for char in '/?#@\\') or host != host.strip():
        raise ValueError(f'not a host name: {host!r}')
    name = (urlsplit(f'//{host}').hostname or '').rstrip('.')
    if not name:
        raise ValueError(f'not a host name: {host!r}')
    return name


def is_allowed_host(host: str | None, allowed_names: Iterable[str]) -> bool:
    """Determine whether the ``Host`` header rules out DNS rebinding.

    The attack needs a domain name the attacker controls, so IP addresses and
    ``localhost`` are safe. Any other name has to be allowed explicitly.

    Args:
        host: Value of the ``Host`` header. If ``None`` or empty, the request does
            not come from a browser and is allowed.
        allowed_names: Additional names, as returned by :func:`parse_host_name`.

    Returns:
        ``True`` if the request can be served.
    """
    if not host:
        return True
    try:
        name = parse_host_name(host)
    except ValueError:
        return False
    if name == 'localhost' or name in allowed_names:
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def make_auth_plugin(
    credentials: Credentials | None,
    realm: str = 'dnsmasq-webconf',
) -> Callable[..., Any]:
    """Create an authentication decorator for bottle.

    Args:
        credentials: Required credentials. If ``None``, no authentication is done.
        realm: Realm name for BASIC authentication.

    Returns:
        A decorator that wraps route functions.
    """
    # bottle has side effects on import, so import it only where it is used
    import bottle

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if credentials is not None:
                auth = bottle.request.auth  # (user, password) or None
                if not credentials.verify(*(auth or (None, None))):
                    # Return WWW-Authenticate to prompt the browser to authenticate
                    raise bottle.HTTPError(
                        401,
                        'Authentication required',
                        **{'WWW-Authenticate': f'Basic realm="{realm}"'},
                    )
            return func(*args, **kwargs)

        return wrapper

    return decorator


def require_same_origin() -> None:
    """Ensure the current request is same-origin.

    Raises:
        bottle.HTTPError: If the request is cross-origin (403).
    """
    import bottle

    origin = bottle.request.get_header('Origin')
    host = bottle.request.get_header('Host')
    if not is_same_origin(origin, host):
        raise bottle.HTTPError(403, 'Cross-origin requests are rejected')
