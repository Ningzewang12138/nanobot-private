"""Tests for _is_local_endpoint detection and keepalive configuration."""

from unittest.mock import MagicMock

from nanobot.providers.openai_compat_provider import (
    _KEEPALIVE_EXPIRY_S,
    OpenAICompatProvider,
    _is_local_endpoint,
)


def _make_spec(is_local: bool = False) -> MagicMock:
    spec = MagicMock()
    spec.is_local = is_local
    return spec


class TestIsLocalEndpoint:
    """Test the _is_local_endpoint helper."""

    def test_spec_is_local_true(self):
        assert _is_local_endpoint(_make_spec(is_local=True), None) is True

    def test_spec_is_local_false_no_base(self):
        assert _is_local_endpoint(_make_spec(is_local=False), None) is False

    def test_no_spec_no_base(self):
        assert _is_local_endpoint(None, None) is False

    def test_localhost(self):
        assert _is_local_endpoint(None, "http://localhost:1234/v1") is True

    def test_localhost_https(self):
        assert _is_local_endpoint(None, "https://localhost:8080/v1") is True

    def test_loopback_127(self):
        assert _is_local_endpoint(None, "http://127.0.0.1:11434/v1") is True

    def test_private_192_168(self):
        assert _is_local_endpoint(None, "http://192.168.8.188:1234/v1") is True

    def test_private_10(self):
        assert _is_local_endpoint(None, "http://10.0.0.5:8000/v1") is True

    def test_private_172_16(self):
        assert _is_local_endpoint(None, "http://172.16.0.1:1234/v1") is True

    def test_private_172_31(self):
        assert _is_local_endpoint(None, "http://172.31.255.255:1234/v1") is True

    def test_not_private_172_32(self):
        assert _is_local_endpoint(None, "http://172.32.0.1:1234/v1") is False

    def test_docker_internal(self):
        assert _is_local_endpoint(None, "http://host.docker.internal:11434/v1") is True

    def test_ipv6_loopback(self):
        assert _is_local_endpoint(None, "http://[::1]:1234/v1") is True

    def test_public_api(self):
        assert _is_local_endpoint(None, "https://api.openai.com/v1") is False

    def test_openrouter(self):
        assert _is_local_endpoint(None, "https://openrouter.ai/api/v1") is False

    def test_spec_overrides_public_url(self):
        """spec.is_local=True takes precedence even with a public-looking URL."""
        assert _is_local_endpoint(_make_spec(is_local=True), "https://api.example.com/v1") is True

    def test_case_insensitive(self):
        assert _is_local_endpoint(None, "http://LOCALHOST:1234/v1") is True

    def test_trailing_slash(self):
        assert _is_local_endpoint(None, "http://192.168.1.1:8080/v1/") is True

    def test_public_hostname_containing_localhost_is_not_local(self):
        assert _is_local_endpoint(None, "https://notlocalhost.example/v1") is False

    def test_public_hostname_containing_private_ip_prefix_is_not_local(self):
        assert _is_local_endpoint(None, "https://api10.example.com/v1") is False

    def test_url_without_scheme(self):
        assert _is_local_endpoint(None, "192.168.1.1:8080/v1") is True


class TestLocalKeepaliveConfig:
    """Verify that local endpoints get keepalive_expiry=0."""

    async def test_local_spec_disables_keepalive(self):
        spec = _make_spec(is_local=True)
        spec.env_key = ""
        spec.default_api_base = "http://localhost:11434/v1"
        provider = OpenAICompatProvider(
            api_key="test", api_base="http://localhost:11434/v1", spec=spec,
        )
        await provider._ensure_client()
        pool = provider._client._client._transport._pool
        assert pool._keepalive_expiry == 0

    async def test_lan_ip_disables_keepalive(self):
        """A generic 'openai' spec with a LAN IP should still disable keepalive."""
        spec = _make_spec(is_local=False)
        spec.env_key = ""
        spec.default_api_base = None
        provider = OpenAICompatProvider(
            api_key="test", api_base="http://192.168.8.188:1234/v1", spec=spec,
        )
        await provider._ensure_client()
        pool = provider._client._client._transport._pool
        assert pool._keepalive_expiry == 0

    async def test_cloud_keeps_connections_across_think_time(self):
        """Cloud pools must outlive the pauses between turns of a conversation.

        The SDK default expires idle connections after 5s, so user think-time
        or a long tool call made the next turn pay a fresh TLS handshake.
        """
        spec = _make_spec(is_local=False)
        spec.env_key = ""
        spec.default_api_base = "https://api.openai.com/v1"
        provider = OpenAICompatProvider(
            api_key="test", api_base=None, spec=spec,
        )
        await provider._ensure_client()
        pool = provider._client._client._transport._pool
        assert pool._keepalive_expiry == _KEEPALIVE_EXPIRY_S
        assert _KEEPALIVE_EXPIRY_S >= 60


class TestPrewarm:
    """Prewarm opens the connection without spending tokens."""

    async def test_prewarm_issues_no_model_request(self):
        spec = _make_spec(is_local=False)
        spec.env_key = ""
        spec.default_api_base = "https://api.example.com/v1"
        provider = OpenAICompatProvider(
            api_key="test", api_base=None, spec=spec,
        )
        await provider._ensure_client()

        requests: list[tuple[str, str]] = []

        async def fake_head(url, **kwargs):
            requests.append(("HEAD", str(url)))
            return MagicMock(status_code=404)

        async def fail_chat(*_args, **_kwargs):
            raise AssertionError("prewarm must not call the model")

        provider._http_client.head = fake_head
        provider._client.chat.completions.create = fail_chat

        await provider.prewarm()

        assert requests == [("HEAD", "https://api.example.com/v1")]

    async def test_prewarm_skips_local_endpoints(self):
        """Local pools keep no idle connections, so warming them is pointless."""
        spec = _make_spec(is_local=True)
        spec.env_key = ""
        spec.default_api_base = "http://localhost:11434/v1"
        provider = OpenAICompatProvider(
            api_key="test", api_base="http://localhost:11434/v1", spec=spec,
        )

        await provider.prewarm()

        # No client was even built for a skipped prewarm.
        assert provider._client is None

    async def test_prewarm_survives_an_unreachable_provider(self):
        """A provider that is down at startup must not break the agent loop."""
        spec = _make_spec(is_local=False)
        spec.env_key = ""
        spec.default_api_base = "https://api.example.com/v1"
        provider = OpenAICompatProvider(
            api_key="test", api_base=None, spec=spec,
        )
        await provider._ensure_client()

        async def boom(*_args, **_kwargs):
            raise OSError("name resolution failed")

        provider._http_client.head = boom

        await provider.prewarm()  # must not raise

    async def test_base_provider_prewarm_is_a_noop(self):
        from nanobot.providers.base import LLMProvider

        assert await LLMProvider.prewarm(MagicMock()) is None
