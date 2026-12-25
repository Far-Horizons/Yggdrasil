# Cert Spotter (SSLMate): certificates from the certificate logs that haven't expired yet, oldest first.
# https://sslmate.com/help/reference/ct_search_api_v1
# Every page counts towards its 10 whole-domain requests an hour, so on a big domain a run may not reach the end; the next one
# goes on from there (decision CO8).
from Vor.VorResults import CERTIFICATES
from Vor.VorSource import OPTIONAL_KEY, Answer, Question, Source, bearer, hit, listed
from urllib.parse import urlencode


class CertSpotter(Source):
    name = "certspotter"
    knows_from = CERTIFICATES
    key = OPTIONAL_KEY
    continues = True

    def question(self, domain, place, key):
        about = {"domain": domain, "include_subdomains": "true", "expand": "dns_names"}
        if place is not None:
            about["after"] = place
        return Question("https://api.certspotter.com/v1/issuances?" + urlencode(about), bearer(key))

    def read(self, domain, data, headers, place):
        # a revoked certificate is no sign that its name is in use, however long it would have been valid
        hits = [hit(name, first_seen=one["not_before"], valid_until=None if one.get("revoked") else one["not_after"])
                for one in listed(data) for name in listed(one["dns_names"])]
        if not data:
            return Answer(hits, place=place)
        last = str(data[-1]["id"])
        # it says in a header whether the next page has anything, which saves asking for an empty one
        more = 'results="false"' not in headers.get("link", "")
        return Answer(hits, onward=last if more else None, place=last)
