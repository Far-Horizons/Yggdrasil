# OTX (LevelBlue, formerly AlienVault): names seen in DNS, with the first and last day, all in one answer.
# https://otx.alienvault.com/assets/static/external_api.html. For non-commercial use (decision CO2).
from Vor.VorResults import DNS_DATA
from Vor.VorSource import REQUIRED_KEY, Answer, Question, Source, hit, listed


class OTX(Source):
    name = "otx"
    knows_from = DNS_DATA
    key = REQUIRED_KEY

    def question(self, domain, place, key):
        return Question(f"https://otx.alienvault.com/api/v1/indicators/domain/{domain}/passive_dns", {"X-OTX-API-KEY": key})

    def read(self, domain, data, headers, place):
        return Answer([hit(one["hostname"], one.get("first"), one.get("last")) for one in listed(data["passive_dns"])])
