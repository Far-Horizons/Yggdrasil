# Chaos (ProjectDiscovery): names seen in DNS, all of a domain in one answer. https://github.com/projectdiscovery/chaos-client
from Vor.VorResults import DNS_DATA
from Vor.VorSource import REQUIRED_KEY, Answer, Question, Source, hit, listed


class Chaos(Source):
    name = "chaos"
    knows_from = DNS_DATA
    key = REQUIRED_KEY

    def question(self, domain, place, key):
        return Question(f"https://dns.projectdiscovery.io/dns/{domain}/subdomains", {"Authorization": key})     # the bare key, no "Bearer"

    def read(self, domain, data, headers, place):
        # only the part in front of the domain: "www", "*.dev"
        return Answer([hit(f"{part}.{domain}") for part in listed(data["subdomains"]) if part])
