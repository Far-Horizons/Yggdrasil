# Every source there is (decision CO2). Adding one: a file with a class like the others, a line here, its name in
# VorConfig.SOURCES, and its host in Bifrost's list of services (BifrostServices).
#
# crt.sh is left out on purpose (decision CO3): its terms (https://www.sectigo.com/terms-of-use) name crt.sh and forbid any
# "robot, spider, or other automatic device".
from Vor.VorCertSpotter import CertSpotter
from Vor.VorChaos import Chaos
from Vor.VorHexawatch import Hexawatch
from Vor.VorOTX import OTX
from Vor.VorSource import Source
from Vor.VorTHC import THC
from Vor.VorVirusTotal import VirusTotal

ALL: dict[str, Source] = {source.name: source for source in (CertSpotter(), Hexawatch(), THC(), Chaos(), VirusTotal(), OTX())}
