"""Fail closed if an operator-owned HTTPS IPv4 probe is unhealthy or stale."""
from http.client import HTTPSConnection
from ipaddress import IPv4Address
from pathlib import Path
import os
import re
import socket
from subprocess import Popen
from time import monotonic, sleep

EXPECTED = b"43.130.111.198"
CONFIG = "/etc/mx-egress/squid.conf"


def healthy(host, address):
    start = monotonic()
    conn = HTTPSConnection(host, timeout=4, source_address=(address, 0))
    try:
        conn.request("GET", "/ip", headers={"Cache-Control": "no-store", "Connection": "close"})
        res = conn.getresponse()
        return res.status == 200 and res.read(65).strip() == EXPECTED and monotonic() - start < 8
    except (OSError, ValueError):
        return False
    finally:
        conn.close()


def notify(message):
    path = os.environ["NOTIFY_SOCKET"]
    if path.startswith("@"):
        path = "\0" + path[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
        client.sendto(message, path)


def supervise(host, address):
    if not healthy(host, address):
        raise SystemExit("MX egress not verified")
    squid = Popen(["/usr/sbin/squid", "-N", "-f", CONFIG])
    try:
        notify(b"READY=1\nWATCHDOG=1")
        while squid.poll() is None:
            sleep(8)
            if not healthy(host, address):
                raise SystemExit("MX egress no longer verified")
            notify(b"WATCHDOG=1")
        raise SystemExit("MX proxy exited")
    finally:
        if squid.poll() is None:
            squid.kill()
            squid.wait()


if __name__ == "__main__":
    host = os.environ["MX_ECHO_HOST"]
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", host):
        raise SystemExit("Invalid echo host")
    addresses = re.findall(r"^tcp_outgoing_address (\S+)$", Path(CONFIG).read_text(), re.M)
    if len(addresses) != 1:
        raise SystemExit("Single explicit source IPv4 required")
    ip = IPv4Address(addresses[0])
    if ip.is_unspecified or ip.is_loopback or ip.is_multicast:
        raise SystemExit("Invalid outbound address")
    supervise(host, str(ip))
