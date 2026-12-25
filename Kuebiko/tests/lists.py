# Small public lists, made up for the tests, in the shape of the real ones, and a stand-in for GitHub
import json
import pathlib
from Kuebiko import KuebikoLists
from Kuebiko.KuebikoUpdate import COMMIT_URL, FILE_URL

CATEGORIES = {"1": {"name": "CMS"}, "2": {"name": "Analytics"}, "3": {"name": "Web servers"}, "4": {"name": "Programming languages"}}
TECHNOLOGIES = {
    "Pagemaker": {"cats": [1], "cpe": "cpe:2.3:a:acme:pagemaker:*:*:*:*:*:*:*:*", "meta": {"generator": "^Pagemaker ?([\\d.]+)?\\;version:\\1"}, "scriptSrc": ["/pm-content/"], "implies": ["Ruler"]},
    "Ruler": {"cats": [4], "headers": {"X-Powered-By": "^Ruler/?([\\d.]+)?\\;version:\\1"}, "cookies": {"RULERID": ""}},
    "Swifty": {"cats": [3], "cpe": "cpe:/a:swifty:swifty", "headers": {"Server": "swifty(?:/([\\d.]+))?\\;version:\\1"}},
    "Peeker": {"cats": [2], "scriptSrc": ["peeker\\.example/(?:v([\\d.]+)/)?p\\.js\\;version:\\1"]},
}
SERVERS = """<fingerprints matches="http_header.server">
  <fingerprint pattern="^Swifty/([\\d.]+)(?: \\((\\w+)\\))?$"><description>Swifty</description><example service.version="1.2">Swifty/1.2</example>
    <param pos="0" name="service.vendor" value="Swifty"/><param pos="0" name="service.product" value="HTTPD"/><param pos="1" name="service.version"/>
    <param pos="0" name="service.cpe23" value="cpe:/a:swifty:swifty:{service.version}"/><param pos="0" name="os.product" value="BoxOS"/><param pos="0" name="os.certainty" value="0.6"/></fingerprint>
</fingerprints>"""
ICONS = """matchers:
      - type: dsl
        name: "gatekeeper"
        dsl:
          - "status_code==200 && (\\"-12345\\" == mmh3(base64_py(body)))"
"""


def files():
    # every file of every list, by its address in the repo
    found = {("enthec/webappanalyzer", f): b"{}" for f in KuebikoLists.PUBLIC_LISTS[0].files}
    found["enthec/webappanalyzer", "src/categories.json"] = json.dumps(CATEGORIES).encode()
    found["enthec/webappanalyzer", "src/technologies/a.json"] = json.dumps(TECHNOLOGIES).encode()
    found |= {("rapid7/recog", f): b"<fingerprints/>" for f in KuebikoLists.PUBLIC_LISTS[1].files}
    found["rapid7/recog", "xml/http_servers.xml"] = SERVERS.encode()
    found["projectdiscovery/nuclei-templates", KuebikoLists.PUBLIC_LISTS[2].files[0]] = ICONS.encode()
    return found


class GitHub:
    """What the update asks, answered from memory. files can be changed, and with it the commit."""

    def __init__(self):
        self.files, self.commits, self.asked = files(), {one.repo: "a" * 40 for one in KuebikoLists.PUBLIC_LISTS}, []

    def __call__(self, url):
        self.asked.append(url)
        for one in KuebikoLists.PUBLIC_LISTS:
            commit = self.commits[one.repo]
            if url == COMMIT_URL.format(repo=one.repo, branch=one.branch):
                if isinstance(commit, bytes):
                    return commit
                return json.dumps({"sha": commit, "commit": {"committer": {"date": "2026-12-20T08:00:00Z"}}}).encode()
            for file in one.files:
                if url == FILE_URL.format(repo=one.repo, commit=commit, file=file):
                    content = self.files[one.repo, file]
                    if isinstance(content, Exception):
                        raise content
                    return content
        raise AssertionError(f"nobody expected {url}")


def folders(path):
    return sorted(one.name for one in pathlib.Path(path).iterdir())
