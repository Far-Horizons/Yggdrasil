# The real `skuld` command, for the temporary targets folder and databases of a test: conftest.py sets where they are
import os
import pathlib
from Heimdall import HeimdallConfig
from Skuld import SkuldConfig
from Skuld.Skuld import main

HeimdallConfig.HEIMDALL_CONFIG = pathlib.Path(os.environ["TEST_HEIMDALL_CONFIG"])
SkuldConfig.SKULD_CONFIG = pathlib.Path(os.environ["TEST_SKULD_CONFIG"])
main()
