# Hexawatch: names from the certificate logs since October 2024, one line per name. https://hexawatch.eu/docs/
# Without a paid plan it gives one page: at most 1,000 names per domain without a key, 10,000 with a free one.
from Vor.VorResults import CERTIFICATES
from Vor.VorSource import OPTIONAL_KEY, Answer, Question, Source, bearer, hit, listed
from urllib.parse import urlencode


class Hexawatch(Source):
    name = "hexawatch"
    knows_from = CERTIFICATES
    key = OPTIONAL_KEY

    def question(self, domain, place, key):
        about = {"q": f"*.{domain}"} | ({"cursor": place} if place is not None else {})
        return Question("https://api.hexawatch.eu/api/search?" + urlencode(about), bearer(key))

    def read(self, domain, data, headers, place):
        found = listed(data["hits"])
        hits = [hit(one["san"], first_seen=one.get("not_before"), valid_until=one.get("not_after")) for one in found]
        onward = data.get("next_cursor") or None
        most = headers.get("x-hexawatch-max-depth", "")
        full = onward is None and most.isdecimal() and len(found) >= int(most)
        return Answer(hits, onward, missing=f"it gives at most {int(most):,} names per domain on this plan" if full else "")
