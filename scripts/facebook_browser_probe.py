"""Find the visible photos for an exact public Facebook post in isolated Chrome."""
import json
import os
import re
import sys
import tempfile
from contextlib import closing, suppress
from urllib.parse import parse_qs, urljoin, urlsplit

HOSTS = {"facebook.com", "www.facebook.com", "m.facebook.com"}
POST = re.compile(r"/([a-zA-Z0-9_.-]+)/posts/(?:[^/]+/)?([0-9]{1,32})/?")
ID = re.compile(r"[0-9]{1,32}")


def facebook_url(url):
    try:
        p = urlsplit(url)
        if (p.scheme == "https" and p.hostname in HOSTS and p.port in {None, 443}
                and p.username is None and p.password is None):
            return p
    except ValueError:
        pass
    return None


def post_key(url):
    p = facebook_url(url)
    m = POST.fullmatch(p.path) if p else None
    return m[2] if m and m[1].casefold() != "groups" else None


def matching_photos(hrefs, page_url, key):
    if post_key(page_url) != key:
        return []
    out = []
    album = f"pcb.{key}"
    for href in hrefs:
        p = facebook_url(urljoin(page_url, href))
        if not p or p.path.rstrip("/") not in {"/photo", "/photo.php"}:
            continue
        query = parse_qs(p.query)
        ids = query.get("fbid", [])
        if query.get("set") != [album] or len(ids) != 1 or not ID.fullmatch(ids[0]):
            continue
        if ids[0] not in out:
            out.append(ids[0])
    return out[:10]


def probe(url):
    from playwright.sync_api import Error, sync_playwright

    key = post_key(url)
    if not key or len(url) > 2048:
        return None
    url = url.split("?", 1)[0].split("#", 1)[0]
    with tempfile.TemporaryDirectory(prefix="bot-fb-browser-") as home, sync_playwright() as pw:
        env = {"PATH": "/usr/bin:/bin", "HOME": home, "LANG": "C.UTF-8",
               "XDG_CONFIG_HOME": home, "XDG_CACHE_HOME": home}
        with closing(pw.chromium.launch(
            channel="chrome", headless=True, chromium_sandbox=True, timeout=10000, env=env,
        )) as browser:
            context = browser.new_context(accept_downloads=False, locale="en-US")
            page = context.new_page()

            def route_request(route):
                p = urlsplit(route.request.url)
                host = p.hostname or ""
                if (p.scheme != "https" or p.port not in {None, 443}
                        or (host not in HOSTS and not host.endswith(".fbcdn.net"))
                        or route.request.resource_type in {"image", "font", "media"}):
                    route.abort()
                else:
                    route.continue_()

            context.route("**/*", route_request)
            response = page.goto(url, wait_until="domcontentloaded", timeout=14000)
            if response is None or not response.ok or post_key(page.url) != key:
                return None
            # The public site sometimes shows an optional login popup. Only
            # dismiss a visible, ordinary Close button; never log in or solve a challenge.
            with suppress(Error):
                page.get_by_role("button", name="Close", exact=True).first.click(timeout=2200)
            try:
                page.wait_for_function(
                    """key => [...document.querySelectorAll('a[href]')].some(
                        a => a.href.includes('set=pcb.' + key) && a.getClientRects().length
                    )""",
                    arg=key, timeout=6500,
                )
            except Error:
                return None
            hrefs = page.locator('a[href*="set=pcb."]').evaluate_all(
                "(links) => links.filter(a => a.getClientRects().length).map(a => a.href)"
            )
            ids = matching_photos(hrefs, page.url, key)
            return {"post": key, "photos": ids} if ids else None


if __name__ == "__main__":
    try:
        result = probe(sys.argv[1]) if len(sys.argv) == 2 else None
    except Exception as exc:
        # Do not dump browser diagnostics or page URLs into the bot logs.
        print(f"Chrome probe failed: {type(exc).__name__}", file=sys.stderr)
        result = None
    if result is None:
        raise SystemExit(1)
    print(json.dumps(result))
