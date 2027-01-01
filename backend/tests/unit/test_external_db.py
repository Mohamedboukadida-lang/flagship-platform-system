"""The address guard and the target format of core/external_db.py (M5 slice 3)."""

import ipaddress
import socket

import pytest

from lotse.core import external_db
from lotse.core.external_db import AddressRefused, Target, address_allowed, resolve

NONE: list[external_db.IPNetwork] = []
LOOPBACK_ONLY = [ipaddress.ip_network("127.0.0.1/32")]

REFUSED = {
    "loopback": "127.0.0.1",
    "loopback, other": "127.8.9.10",
    "loopback IPv6": "::1",
    "unspecified": str(ipaddress.IPv4Address(0)),
    "unspecified IPv6": "::",
    "private 10/8": "10.1.2.3",
    "private 172.16/12": "172.20.0.5",
    "private 192.168/16": "192.168.1.1",
    "carrier-grade NAT": "100.64.0.1",
    "link-local": "169.254.10.20",
    "cloud metadata": "169.254.169.254",
    "link-local IPv6": "fe80::1",
    "link-local IPv6 with a scope": "fe80::1%2",
    "unique-local IPv6": "fd12:3456::1",
    "AWS metadata over IPv6": "fd00:ec2::254",
    "benchmarking": "198.18.0.1",
    "documentation": "192.0.2.10",
    "documentation IPv6": "2001:db8::1",
    "reserved": "240.0.0.1",
    "broadcast": "255.255.255.255",
    "multicast": "224.0.0.1",
    "multicast, global scope": "233.252.0.1",
    "multicast IPv6": "ff0e::1",
    "IPv4-mapped loopback": "::ffff:127.0.0.1",
    "IPv4-mapped private": "::ffff:10.0.0.1",
    "IPv4-mapped metadata": "::ffff:169.254.169.254",
    "6to4 of a private address": "2002:a00:1::1",
    "NAT64 of a private address": "64:ff9b::a00:1",
    "NAT64 of the metadata address": "64:ff9b::a9fe:a9fe",
    "Teredo": "2001:0:4136:e378:8000:63bf:3fff:fdd2",
}

ACCEPTED = {
    "public IPv4": "8.8.8.8",
    "public IPv4, other": "203.0.114.7",
    "public IPv6": "2001:4860:4860::8888",
    "IPv4-mapped public": "::ffff:8.8.8.8",
    "NAT64 of a public address": "64:ff9b::808:808",
}


@pytest.mark.parametrize("address", REFUSED.values(), ids=REFUSED.keys())
def test_addresses_that_are_not_global_are_refused(address: str) -> None:
    assert not address_allowed(ipaddress.ip_address(address), NONE)


@pytest.mark.parametrize("address", ACCEPTED.values(), ids=ACCEPTED.keys())
def test_global_addresses_pass(address: str) -> None:
    assert address_allowed(ipaddress.ip_address(address), NONE)


def test_an_allowed_network_lets_its_addresses_through() -> None:
    assert address_allowed(ipaddress.ip_address("127.0.0.1"), LOOPBACK_ONLY)
    assert address_allowed(ipaddress.ip_address("::ffff:127.0.0.1"), LOOPBACK_ONLY)


def test_an_allowed_network_lets_nothing_else_through() -> None:
    assert not address_allowed(ipaddress.ip_address("127.0.0.2"), LOOPBACK_ONLY)
    assert not address_allowed(ipaddress.ip_address("::1"), LOOPBACK_ONLY)
    assert not address_allowed(ipaddress.ip_address("169.254.169.254"), LOOPBACK_ONLY)


def test_an_address_that_carries_an_allowed_one_still_needs_to_pass_itself() -> None:
    # 6to4 of 127.0.0.1: the IPv6 address is not global and not in the allowed network.
    assert not address_allowed(ipaddress.ip_address("2002:7f00:1::1"), LOOPBACK_ONLY)


def answers(*addresses: str) -> object:
    async def fake(host: str, port: int) -> list[str]:
        return list(addresses)

    return fake


async def test_a_name_is_resolved_once_and_its_address_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def fake(host: str, port: int) -> list[str]:
        calls.append(host)
        return ["8.8.8.8", "8.8.8.8", "8.8.4.4"]

    monkeypatch.setattr(external_db, "_getaddrinfo", fake)
    assert await resolve("db.example.test", 5432, NONE) == ipaddress.ip_address("8.8.8.8")
    assert calls == ["db.example.test"]


async def test_a_name_that_resolves_to_a_private_address_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(external_db, "_getaddrinfo", answers("10.0.0.5"))
    with pytest.raises(AddressRefused) as refused:
        await resolve("db.example.test", 5432, NONE)
    assert refused.value.reason == "address_not_allowed"


async def test_one_bad_answer_among_good_ones_refuses_the_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(external_db, "_getaddrinfo", answers("8.8.8.8", "169.254.169.254"))
    with pytest.raises(AddressRefused) as refused:
        await resolve("db.example.test", 5432, NONE)
    assert refused.value.reason == "address_not_allowed"


async def test_a_name_that_does_not_resolve_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fails(host: str, port: int) -> list[str]:
        raise socket.gaierror(socket.EAI_NONAME, "no such name")

    monkeypatch.setattr(external_db, "_getaddrinfo", fails)
    with pytest.raises(AddressRefused) as refused:
        await resolve("nowhere.example.test", 5432, NONE)
    assert refused.value.reason == "host_not_found"


async def test_no_answers_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(external_db, "_getaddrinfo", answers())
    with pytest.raises(AddressRefused) as refused:
        await resolve("empty.example.test", 5432, NONE)
    assert refused.value.reason == "host_not_found"


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "127.1", "0x7f.0.0.1", "::1"])
async def test_the_real_resolver_refuses_loopback_in_any_spelling(host: str) -> None:
    with pytest.raises(AddressRefused):
        await resolve(host, 5432, NONE)


def target() -> Target:
    return Target(
        host="db.example.test",
        port=5432,
        database="shop",
        user="reader",
        password="a-password-to-hide",
        tls="require",
    )


def test_a_target_round_trips_through_its_bytes() -> None:
    assert Target.from_bytes(target().to_bytes()) == target()


def test_a_target_of_another_format_is_refused() -> None:
    with pytest.raises(ValueError, match="format"):
        Target.from_bytes(b'{"format": 2, "host": "h"}')


def test_a_targets_repr_leaves_the_password_out() -> None:
    assert "a-password-to-hide" not in repr(target())
    assert "a-password-to-hide" not in str(target())
