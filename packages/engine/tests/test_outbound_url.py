"""Where the engine may send a request whose address an organization typed in.

Up to 1.1.0 an MCP server's URL went straight into the engine's HTTP client: an
organization member could point it at the engine's own Redis, PostgREST or
GoTrue, at the cloud's metadata service, at anything the stack's network reaches
(CodeQL py/partial-ssrf, routes/mcp.py). core/outbound_url.py now resolves the
name once, refuses any address that is not public unless the operator listed the
host in MCP_ALLOWED_HOSTS, and pins the request to the address it checked.
"""
import ipaddress

import pytest

from core.outbound_url import OutboundURLRefused, allowed_hosts, check_outbound_url, joined


def resolver(table):
    """getaddrinfo from a table; an address literal resolves to itself, as it does for real."""
    async def resolve(host, port):
        try:
            return [str(ipaddress.ip_address(host))]
        except ValueError:
            pass
        if host not in table:
            raise OSError("no such host")
        return list(table[host])
    return resolve


PUBLIC = "93.184.215.14"
DNS = resolver({
    "tools.example.com": [PUBLIC],
    "redis": ["172.18.0.5"],
    "rebind.example.com": [PUBLIC, "10.0.0.7"],
    "mcp-tools": ["172.18.0.9"],
    "v6.example.com": ["2606:4700::6810:84e5"],
})


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "http://127.0.0.1:6379",
    "http://localhost:8000",
    "http://169.254.169.254/latest/meta-data",
    "http://10.1.2.3:3000",
    "http://192.168.1.10",
    "http://172.16.0.1",
    "http://100.64.0.1",
    "http://0.0.0.0:8000",
    "http://[::1]:8000",
    "http://[::ffff:127.0.0.1]:8000",
    "http://[fd00::1]",
    "http://[fe80::1]",
    "http://224.0.0.1",
    "http://redis:6379",
    "http://rebind.example.com",
])
async def test_an_address_inside_a_private_network_is_refused(url):
    resolve = DNS
    if "localhost" in url:
        resolve = resolver({"localhost": ["127.0.0.1", "::1"]})
    with pytest.raises(OutboundURLRefused):
        await check_outbound_url(url, allowed=[], resolve=resolve)


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "gopher://tools.example.com:70/",
    "ftp://tools.example.com/",
    "http://user:pass@tools.example.com/",
    "http://tools.example.com/?next=http://127.0.0.1",
    "http://tools.example.com:99999/",
    "http:///nohost",
    "http://no-such-host.invalid/",
])
async def test_what_is_not_a_plain_http_url_to_a_known_host_is_refused(url):
    with pytest.raises(OutboundURLRefused):
        await check_outbound_url(url, allowed=[], resolve=DNS)


@pytest.mark.asyncio
async def test_a_public_server_is_pinned_to_the_address_that_was_checked():
    pinned = await check_outbound_url("https://tools.example.com/base/", allowed=[], resolve=DNS)
    url, kwargs = joined(pinned, "/mcp/tools")
    assert url == "https://%s:443/base/mcp/tools" % PUBLIC
    assert kwargs["headers"] == {"Host": "tools.example.com"}
    assert kwargs["extensions"] == {"sni_hostname": "tools.example.com"}  # TLS still checks the name
    assert kwargs["follow_redirects"] is False

    v6 = await check_outbound_url("http://v6.example.com:3001", allowed=[], resolve=DNS)
    assert v6.url == "http://[2606:4700::6810:84e5]:3001" and v6.host_header == "v6.example.com:3001"
    assert v6.sni_hostname is None


@pytest.mark.asyncio
async def test_the_operator_allows_a_server_on_its_own_network_by_name():
    for allowed in (["mcp-tools"], ["mcp-tools:3001"], ["MCP-Tools:3001"]):
        pinned = await check_outbound_url("http://mcp-tools:3001", allowed=allowed, resolve=DNS)
        assert pinned.url == "http://172.18.0.9:3001"
    with pytest.raises(OutboundURLRefused):  # another port of the same host is not listed
        await check_outbound_url("http://mcp-tools:3002", allowed=["mcp-tools:3001"], resolve=DNS)
    with pytest.raises(OutboundURLRefused):  # listing one host does not open the others
        await check_outbound_url("http://redis:6379", allowed=["mcp-tools"], resolve=DNS)


def test_the_allow_list_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", " mcp-tools:3001, Tools.Internal ,,")
    assert allowed_hosts() == {"mcp-tools:3001", "tools.internal"}
    monkeypatch.delenv("MCP_ALLOWED_HOSTS")
    assert allowed_hosts() == set()
