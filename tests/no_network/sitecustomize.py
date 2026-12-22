# Python imports a module of this name by itself when it starts, before anything else. With this folder on PYTHONPATH
# (tests/separate_process.py) a separate process a test starts can't send anything: every attempt raises, whatever
# library makes it. The guards in conftest.py only reach the test process itself.
import sys

SENDING = {"socket.connect", "socket.sendto", "socket.sendmsg", "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}


def no_network(event, args):
    if event in SENDING:
        raise RuntimeError(f"a test started a process that tried to use the network ({event} {args[1:] or args})")


sys.addaudithook(no_network)        # can't be removed again, by design of Python
