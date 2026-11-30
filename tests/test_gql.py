import pytest

from pr_prison.gql import GraphQL, GraphQLError


class Resp:
    def __init__(self, status=200, body=None, text="", headers=None):
        self.status_code, self._body, self.text, self.headers = status, body, text, headers or {}

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class Session:
    def __init__(self, *responses):
        self.responses, self.headers = list(responses), {}

    def post(self, url, json=None, timeout=None):
        return self.responses.pop(0)


RATE = {"cost": 2, "remaining": 10, "limit": 5000, "resetAt": "x"}


def client(*responses):
    return GraphQL(token="t", session=Session(*responses), sleep=lambda s: None)


def test_partial_errors_are_recorded_and_data_returned():
    g = client(Resp(body={"data": {"rateLimit": RATE, "x": 1}, "errors": [{"message": "node failed"}]}))
    assert g.execute("q")["x"] == 1
    assert g.partial_errors == ["GraphQL partial errors (1): node failed"]
    assert g.rate_info()["points_since_start"] == 2


def test_non_json_body_is_retried():
    g = client(Resp(body=ValueError("bad")), Resp(body=["not", "a", "dict"]), Resp(body={"data": {"ok": True}}))
    assert g.execute("q") == {"ok": True}


def test_retry_then_give_up():
    g = client(*[Resp(status=502) for _ in range(5)])
    with pytest.raises(GraphQLError, match="giving up after 5 attempts: HTTP 502"):
        g.execute("q")


def test_secondary_limit_waits_and_retries():
    waits = []
    g = GraphQL(token="t", session=Session(Resp(status=403, text="secondary rate limit", headers={"Retry-After": "3"}),
                                           Resp(body={"data": {"ok": 1}})), sleep=waits.append)
    assert g.execute("q") == {"ok": 1}
    assert waits[0] == 3


def test_errors_without_data_raise():
    with pytest.raises(GraphQLError, match="rate limit exhausted"):
        client(Resp(body={"errors": [{"type": "RATE_LIMITED", "message": "x"}]})).execute("q")
    with pytest.raises(GraphQLError, match="GraphQL errors: boom"):
        client(Resp(body={"errors": [{"message": "boom"}]})).execute("q")
    with pytest.raises(GraphQLError, match="HTTP 401"):
        client(Resp(status=401, text="bad credentials")).execute("q")
