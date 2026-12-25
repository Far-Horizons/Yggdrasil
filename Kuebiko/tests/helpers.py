# Making the files Kuebiko reads. The signatures in these tests are made up for them: none is copied from a public list
import json
import zipfile


def web_site(url="https://www.example.com/", name=None, **more):
    # a site as Muninn writes it
    return {"name": name or url.split("/")[2].split(":")[0], "url": url, "status": 200, "error": None, "hops": [], "final_url": url, "redirect": None, "address": "192.0.2.1", "headers": {},
            "cookies": [], "title": None, "page": None, "size": 0, "cut": False, "favicon": None, "certificate": None, "tls_version": None, "tls_error": None, "as_browser": False, "firewall": None} | more


def web_file(folder, *sites, pages=None, **more):
    # pages: name -> what is in it
    path = folder / "web.json"
    data = {"format": "web", "format_version": 1, "generated_at": "2026-12-25T10:00:00Z", "complete": True, "pages_file": "web.pages.zip" if pages else None, "sites": list(sites)}
    path.write_text(json.dumps(data | more))
    if pages:
        with zipfile.ZipFile(folder / "web.pages.zip", "w", zipfile.ZIP_DEFLATED) as kept:
            for page, body in pages.items():
                kept.writestr(page, body)
    return path
