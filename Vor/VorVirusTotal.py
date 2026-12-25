# VirusTotal: names it came across while looking at files and URLs, without dates. https://docs.virustotal.com/reference/domains-relationships
# The free key is not for commercial products or services (decision CO2), and takes 4 requests a minute and 500 a day.
from Vor.VorResults import DNS_DATA
from Vor.VorSource import REQUIRED_KEY, Answer, Question, Source, hit, listed
from urllib.parse import urlencode

PAGE = 40       # the most names it gives per page


class VirusTotal(Source):
    name = "virustotal"
    knows_from = DNS_DATA
    key = REQUIRED_KEY
    most_per_second = 4 / 60
    knows_nothing = frozenset({404})

    def question(self, domain, place, key):
        about = {"limit": PAGE} | ({"cursor": place} if place is not None else {})
        return Question(f"https://www.virustotal.com/api/v3/domains/{domain}/subdomains?" + urlencode(about), {"x-apikey": key})

    def read(self, domain, data, headers, place):
        return Answer([hit(one["id"]) for one in listed(data["data"])], data.get("meta", {}).get("cursor") or None)
