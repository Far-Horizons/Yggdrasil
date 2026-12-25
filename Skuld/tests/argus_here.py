# The real `argus` command, for the temporary targets folder and store of a test: conftest.py sets where they are
import os
import pathlib
from Argus.Argus import main
from Heimdall import HeimdallConfig
from Mimir import MimirConfig

HeimdallConfig.HEIMDALL_CONFIG = pathlib.Path(os.environ["TEST_HEIMDALL_CONFIG"])
MimirConfig.MIMIR_CONFIG = pathlib.Path(os.environ["TEST_MIMIR_CONFIG"])
main()
