"""
The production engine asks for a Redis password before it starts. The URL
docker-compose.prod.yml builds carries one, so that URL must pass.
"""

import pytest

from security_utils import redis_url_has_password


@pytest.mark.parametrize("url", [
    "redis://:0f3a9c41@redis:6379/0",
    "redis://oxy:0f3a9c41@redis:6379/0",
    "rediss://:a%2Fb@redis:6379/0",
    "unix:///run/redis.sock?password=0f3a9c41",
])
def test_a_url_with_a_password(url):
    assert redis_url_has_password(url)


@pytest.mark.parametrize("url", [
    "redis://redis:6379/0",
    "redis://:@redis:6379/0",
    "redis://password.internal:6379/0",
    "redis://:ab/cd@redis:6379/0",
    "unix:///run/redis.sock?password=",
])
def test_a_url_without_one(url):
    assert not redis_url_has_password(url)
