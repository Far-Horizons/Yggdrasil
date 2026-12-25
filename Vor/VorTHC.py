# ip.thc.org (The Hacker's Choice): names seen in DNS, with the day they were last seen. https://ip.thc.org/docs
# It takes a question as JSON in a POST. Its limit is 250 requests at once and then one every two seconds.
from Vor.VorResults import DNS_DATA
from Vor.VorSource import Answer, Question, Source, hit, listed

PAGE = 1000     # the most names it gives per page


class THC(Source):
    name = "thc"
    knows_from = DNS_DATA
    most_per_second = 0.5

    def question(self, domain, place, key):
        return Question("https://ip.thc.org/api/v1/lookup/subdomains", {}, {"domain": domain, "page_state": place or "", "limit": PAGE})

    def read(self, domain, data, headers, place):
        return Answer([hit(one["domain"], last_seen=one.get("last_seen_on")) for one in listed(data["domains"])], data.get("next_page_state") or None)
