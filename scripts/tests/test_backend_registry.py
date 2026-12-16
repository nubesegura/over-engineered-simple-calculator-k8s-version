"""Tests of scripts/backend_registry.py with fake boto3 clients (spec 003, task M4.4)."""

from __future__ import annotations

from typing import Any

import backend_registry as br
import pytest

DNS = "calc-123.us-east-2.elb.example.invalid"
ZONE = "Z0EXAMPLE123"
REPO = "calculator-repo"
TAGS = {"team-owner": "t", "project-name": "p", "app-name": "a", "repo-name": REPO}
ENVIRON = {"TAG_TEAM_OWNER": "t", "TAG_PROJECT_NAME": "p", "TAG_APP_NAME": "a", "TAG_REPO_NAME": REPO}


class FakeClientError(Exception):
    """Same shape as botocore ClientError: a `response` with the error code."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message)
        self.response = {"Error": {"Code": code, "Message": message}}


class FakePaginator:
    def __init__(self, key: str, items: list[dict[str, Any]], page_size: int) -> None:
        size = max(page_size, 1)
        self.pages = [{key: items[i : i + size]} for i in range(0, len(items), size)] or [{key: []}]

    def paginate(self) -> list[dict[str, Any]]:
        return self.pages


class FakeElb:
    """Load balancers and target groups as {arn: (name, tags)}; `steps` lists what disappears after each poll."""

    def __init__(
        self, balancers: dict[str, Any] | None = None, groups: dict[str, Any] | None = None, page_size: int = 1000
    ) -> None:
        self.balancers = balancers or {}
        self.groups = groups or {}
        self.page_size = page_size
        self.vanished: set[str] = set()  # listed, but describe_tags says NotFound (deleted in between)
        self.states: dict[str, str] = {}  # state code per balancer arn (default: active)
        self.polls = 0
        self.dns: dict[str, tuple[str, str]] = {}

    def get_paginator(self, method: str) -> FakePaginator:
        if method == "describe_load_balancers":
            self.polls += 1
            items = [
                {
                    "LoadBalancerArn": a,
                    "LoadBalancerName": n,
                    "DNSName": self.dns.get(a, ("", ""))[0],
                    "CanonicalHostedZoneId": self.dns.get(a, ("", ""))[1],
                    "State": {"Code": self.states.get(a, "active")},
                }
                for a, (n, _) in self.balancers.items()
            ]
            return FakePaginator("LoadBalancers", items, self.page_size)
        items = [{"TargetGroupArn": a, "TargetGroupName": n} for a, (n, _) in self.groups.items()]
        return FakePaginator("TargetGroups", items, self.page_size)

    def describe_tags(self, ResourceArns: list[str]) -> dict[str, Any]:  # noqa: N803
        assert len(ResourceArns) <= 20
        both = {**self.balancers, **self.groups}
        for arn in ResourceArns:
            if arn in self.vanished:
                code = "LoadBalancerNotFound" if arn in self.balancers else "TargetGroupNotFound"
                raise FakeClientError(code, f"{arn} not found")
        return {
            "TagDescriptions": [
                {"ResourceArn": a, "Tags": [{"Key": k, "Value": v} for k, v in both[a][1].items()]}
                for a in ResourceArns
            ]
        }


class FakeSsm:
    class exceptions:  # noqa: N801
        class ParameterNotFound(Exception):  # noqa: N818
            pass

    def __init__(self, existing: set[str] | None = None) -> None:
        self.params: dict[str, str] = {}
        self.tags: dict[str, list[dict[str, str]]] = {}
        self.existing = existing or set()

    def put_parameter(self, **kw: Any) -> None:
        assert kw["Overwrite"] is True and kw["Type"] == "String"
        self.params[kw["Name"]] = kw["Value"]

    def add_tags_to_resource(self, **kw: Any) -> None:
        self.tags[kw["ResourceId"]] = kw["Tags"]

    def delete_parameter(self, Name: str) -> None:  # noqa: N803
        if Name not in self.existing:
            raise self.exceptions.ParameterNotFound
        self.existing.discard(Name)


def alb_with_dns() -> FakeElb:
    elb = FakeElb({"arn:lb1": ("alb-one", {"repo-name": REPO})})
    elb.dns["arn:lb1"] = (DNS, ZONE)
    return elb


def test_publish_writes_both_parameters_with_tags_and_prints_the_reminder(capsys: pytest.CaptureFixture[str]) -> None:
    ssm = FakeSsm()
    code = br.main(
        ["publish", "--env", "dev", "--context", "oecalc", "--dns-name", DNS],
        br.Clients(ssm, alb_with_dns()),
        ENVIRON,
    )
    out = capsys.readouterr().out
    assert code == 0
    assert ssm.params == {
        "/oecalc/dev/api-backends/eks/dns-name": DNS,
        "/oecalc/dev/api-backends/eks/hosted-zone-id": ZONE,
    }
    tags = {t["Key"]: t["Value"] for t in ssm.tags["/oecalc/dev/api-backends/eks/dns-name"]}
    assert tags == {"team-owner": "t", "project-name": "p", "app-name": "a", "repo-name": REPO, "env-type": "dev"}
    assert "Deploy DEV there" in out and "shared-resources" in out
    assert ZONE not in out and DNS not in out


@pytest.mark.parametrize(
    ("dns", "message"),
    [("bad host!", "unexpected format"), ("other.example.invalid", "no load balancer matches")],
)
def test_publish_refuses_a_bad_or_unknown_address_and_registers_nothing(dns: str, message: str) -> None:
    ssm = FakeSsm()
    with pytest.raises(br.RegistryError, match=message):
        br.publish_backend(br.Clients(ssm, alb_with_dns()), "dev", "oecalc", dns, TAGS)
    assert ssm.params == {}


def test_publish_refuses_a_malformed_zone_id_a_missing_tag_and_a_bad_environment() -> None:
    elb = alb_with_dns()
    elb.dns["arn:lb1"] = (DNS, "not-a-zone")
    with pytest.raises(br.RegistryError, match="hosted zone id"):
        br.publish_backend(br.Clients(FakeSsm(), elb), "dev", "oecalc", DNS, TAGS)
    with pytest.raises(br.RegistryError, match="missing tag values: app-name"):
        br.publish_backend(br.Clients(FakeSsm(), alb_with_dns()), "dev", "oecalc", DNS, {**TAGS, "app-name": ""})
    with pytest.raises(br.RegistryError, match="dev or prod"):
        br.publish_backend(br.Clients(FakeSsm(), alb_with_dns()), "stage", "oecalc", DNS, TAGS)
    with pytest.raises(br.RegistryError, match="context"):
        br.publish_backend(br.Clients(FakeSsm(), alb_with_dns()), "dev", "Bad/Context", DNS, TAGS)


def test_deregister_counts_existing_parameters_and_ignores_absent_ones(capsys: pytest.CaptureFixture[str]) -> None:
    ssm = FakeSsm({"/oecalc/dev/api-backends/eks/dns-name"})
    code = br.main(["deregister", "--env", "dev", "--context", "oecalc"], br.Clients(ssm, FakeElb()), ENVIRON)
    assert code == 0 and "1 of 2" in capsys.readouterr().out and ssm.existing == set()
    assert br.deregister_backend(br.Clients(ssm, FakeElb()), "dev", "oecalc") == 0  # repeatable


def test_leftovers_lists_only_resources_tagged_with_the_repository() -> None:
    elb = FakeElb(
        {"arn:a": ("mine", {"repo-name": REPO}), "arn:b": ("other-app", {"repo-name": "todo-repo"})},
        {"arn:c": ("tg-mine", {"repo-name": REPO}), "arn:d": ("tg-untagged", {})},
    )
    assert br.leftovers(elb, REPO) == ["load balancer mine", "target group tg-mine"]


def test_describe_tags_is_called_with_at_most_twenty_arns() -> None:
    elb = FakeElb({f"arn:{i}": (f"lb{i}", {"repo-name": REPO}) for i in range(45)})
    assert len(br.leftovers(elb, REPO)) == 45


def test_wait_returns_when_the_resources_disappear_and_sleeps_between_polls() -> None:
    elb = FakeElb({"arn:a": ("mine", {"repo-name": REPO})}, {"arn:c": ("tg", {"repo-name": REPO})})
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 1:
            elb.balancers.clear()
        else:
            elb.groups.clear()

    br.wait_until_gone(elb, REPO, 600, 10, sleep)
    assert sleeps == [10, 10] and elb.polls == 3


def test_wait_is_bounded_and_names_what_is_left() -> None:
    elb = FakeElb({"arn:a": ("stuck", {"repo-name": REPO})})
    sleeps: list[float] = []
    with pytest.raises(br.RegistryError, match="still present after 60 seconds: load balancer stuck"):
        br.wait_until_gone(elb, REPO, 60, 20, sleeps.append)
    assert elb.polls == 4 and sleeps == [20, 20, 20]


def test_wait_never_polls_more_than_the_hard_limit() -> None:
    elb = FakeElb({"arn:a": ("stuck", {"repo-name": REPO})})
    with pytest.raises(br.RegistryError):
        br.wait_until_gone(elb, REPO, 10**9, 1, lambda _s: None)
    assert elb.polls == br.MAX_POLLS


def test_wait_with_nothing_present_does_not_sleep_and_rejects_a_bad_name() -> None:
    br.wait_until_gone(FakeElb(), REPO, 60, 10, lambda _s: pytest.fail("must not sleep"))
    with pytest.raises(br.RegistryError, match="repository name"):
        br.wait_until_gone(FakeElb(), "bad name;", 60, 10)


def test_main_wait_gone_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    clients = br.Clients(FakeSsm(), FakeElb())
    assert br.main(["wait-gone", "--env", "dev", "--repo-name", REPO], clients, {}) == 0
    stuck = br.Clients(FakeSsm(), FakeElb({"arn:a": ("stuck", {"repo-name": REPO})}))
    code = br.main(
        ["wait-gone", "--env", "dev", "--repo-name", REPO, "--timeout", "1", "--poll", "1"], stuck, {}, lambda _s: None
    )
    assert code == 1 and "stuck" in capsys.readouterr().err


def test_hosted_zone_id_finds_a_match_on_the_second_page() -> None:
    elb = FakeElb({f"arn:{i}": (f"lb{i}", {}) for i in range(5)}, page_size=2)
    elb.dns["arn:4"] = (DNS, ZONE)  # the last of three pages
    assert len(elb.get_paginator("describe_load_balancers").pages) == 3
    assert br.hosted_zone_id(elb, DNS) == ZONE


def test_leftovers_reads_every_page_of_balancers_and_target_groups() -> None:
    elb = FakeElb(
        {f"arn:lb{i}": (f"lb{i}", {"repo-name": REPO if i == 4 else "other"}) for i in range(5)},
        {f"arn:tg{i}": (f"tg{i}", {"repo-name": REPO if i == 3 else "other"}) for i in range(4)},
        page_size=2,
    )
    assert br.leftovers(elb, REPO) == ["load balancer lb4", "target group tg3"]


def test_a_resource_deleted_between_list_and_describe_counts_as_gone() -> None:
    elb = FakeElb(
        {"arn:a": ("going", {"repo-name": REPO}), "arn:b": ("stays", {"repo-name": REPO})},
        {"arn:c": ("tg-going", {"repo-name": REPO})},
    )
    elb.vanished = {"arn:a", "arn:c"}
    assert br.leftovers(elb, REPO) == ["load balancer stays"]


def test_other_describe_tags_errors_are_not_swallowed() -> None:
    class Throttled(FakeElb):
        def describe_tags(self, ResourceArns: list[str]) -> dict[str, Any]:  # noqa: N803
            raise FakeClientError("Throttling")

    with pytest.raises(FakeClientError):
        br.leftovers(Throttled({"arn:a": ("x", {"repo-name": REPO})}), REPO)


def test_the_repository_tag_is_explicit() -> None:
    assert br.REPO_TAG_KEY == "repo-name"
    assert br.REPO_TAG_KEY in br.TAG_KEYS


def test_wait_fails_loudly_on_an_empty_repository_name() -> None:
    with pytest.raises(br.UsageError, match="repository name is empty"):
        br.wait_until_gone(FakeElb(), "", 60, 10, lambda _s: pytest.fail("must not sleep"))
    assert br.main(["wait-gone", "--env", "dev", "--repo-name", ""], br.Clients(FakeSsm(), FakeElb()), {}) == 2


def test_wait_message_reports_the_time_actually_waited() -> None:
    with pytest.raises(br.RegistryError, match=rf"after {(br.MAX_POLLS - 1) * 3} seconds"):
        br.wait_until_gone(FakeElb({"arn:a": ("stuck", {"repo-name": REPO})}), REPO, 10**9, 3, lambda _s: None)


@pytest.mark.parametrize("option", ["--timeout", "--poll"])
@pytest.mark.parametrize("value", ["0", "-5", "x"])
def test_wait_options_must_be_positive_integers(option: str, value: str) -> None:
    with pytest.raises(SystemExit) as stop:
        br.main(["wait-gone", "--env", "dev", "--repo-name", REPO, option, value], br.Clients(FakeSsm(), FakeElb()), {})
    assert stop.value.code == 2


def test_main_aws_error_prints_only_the_code_and_exits_with_the_access_code(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = "arn:aws:elasticloadbalancing:us-east-2:123456789012:loadbalancer/app/x/1"

    class Denied(FakeElb):
        def get_paginator(self, method: str) -> FakePaginator:
            raise FakeClientError("AccessDenied", secret)

    clients = br.Clients(FakeSsm(), Denied())
    code = br.main(["wait-gone", "--env", "dev", "--repo-name", REPO], clients, {})
    err = capsys.readouterr().err
    assert code == br.EXIT_ACCESS == 3
    assert "AccessDenied" in err and secret not in err and "123456789012" not in err
    publish = ["publish", "--env", "dev", "--context", "oecalc", "--dns-name", DNS]
    assert br.main(publish, clients, ENVIRON) == br.EXIT_ACCESS


def test_main_error_without_a_code_prints_the_exception_type_only(capsys: pytest.CaptureFixture[str]) -> None:
    class Broken(FakeSsm):
        def delete_parameter(self, Name: str) -> None:  # noqa: N803
            raise ConnectionError("host 10.0.0.1 unreachable")

    code = br.main(["deregister", "--env", "dev", "--context", "oecalc"], br.Clients(Broken(), FakeElb()), ENVIRON)
    err = capsys.readouterr().err
    assert code == br.EXIT_ACCESS and "ConnectionError" in err and "10.0.0.1" not in err


def test_main_refusal_and_usage_codes_differ() -> None:
    clients = br.Clients(FakeSsm(), FakeElb())
    assert br.main(["deregister", "--env", "dev", "--context", "Bad/Context"], clients, {}) == br.EXIT_USAGE
    other = ["publish", "--env", "dev", "--context", "oecalc", "--dns-name", "other.example.invalid"]
    assert br.main(other, clients, ENVIRON) == br.EXIT_REFUSED


# --------------------------------------------------------------------------- discovery of the load balancer address
def test_find_balancer_returns_the_address_of_the_one_active_balancer_of_the_repository() -> None:
    elb = FakeElb(
        {"arn:lb1": ("mine", {"repo-name": REPO}), "arn:lb2": ("other-app", {"repo-name": "todo-repo"})},
        page_size=1,
    )
    elb.dns.update({"arn:lb1": (DNS, ZONE), "arn:lb2": ("other.example.invalid", "Z0OTHER")})
    assert br.find_balancer_dns_name(elb, REPO, 60, 10, lambda _s: pytest.fail("must not sleep")) == DNS


def test_find_balancer_waits_while_it_is_provisioning_and_is_bounded() -> None:
    elb = alb_with_dns()
    elb.states["arn:lb1"] = "provisioning"
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            elb.states["arn:lb1"] = "active"

    assert br.find_balancer_dns_name(elb, REPO, 600, 10, sleep) == DNS
    assert sleeps == [10, 10]
    stuck = alb_with_dns()
    stuck.states["arn:lb1"] = "provisioning"
    with pytest.raises(br.RegistryError, match="no active load balancer of the application after 30 seconds"):
        br.find_balancer_dns_name(stuck, REPO, 30, 10, lambda _s: None)
    assert stuck.polls == 4


def test_find_balancer_never_polls_more_than_the_hard_limit() -> None:
    elb = FakeElb()
    with pytest.raises(br.RegistryError):
        br.find_balancer_dns_name(elb, REPO, 10**9, 1, lambda _s: None)
    assert elb.polls == br.MAX_POLLS


def test_find_balancer_refuses_two_balancers_of_the_repository() -> None:
    elb = FakeElb({"arn:a": ("one", {"repo-name": REPO}), "arn:b": ("two", {"repo-name": REPO})})
    elb.dns.update({"arn:a": (DNS, ZONE), "arn:b": ("other.example.invalid", "Z0OTHER")})
    with pytest.raises(br.RegistryError, match="2 load balancers carry the tag"):
        br.find_balancer_dns_name(elb, REPO, 60, 10, lambda _s: None)


def test_find_balancer_rejects_an_empty_or_bad_repository_name() -> None:
    with pytest.raises(br.UsageError, match="repository name is empty"):
        br.find_balancer_dns_name(FakeElb(), "", 60, 10, lambda _s: None)
    with pytest.raises(br.UsageError, match="unexpected format"):
        br.find_balancer_dns_name(FakeElb(), "bad name;", 60, 10, lambda _s: None)


def test_publish_can_discover_the_address_from_the_repository_name(capsys: pytest.CaptureFixture[str]) -> None:
    ssm = FakeSsm()
    code = br.main(
        ["publish", "--env", "dev", "--context", "oecalc", "--repo-name", REPO],
        br.Clients(ssm, alb_with_dns()),
        ENVIRON,
        lambda _s: None,
    )
    assert code == 0
    assert ssm.params["/oecalc/dev/api-backends/eks/dns-name"] == DNS
    assert DNS not in capsys.readouterr().out


def test_publish_needs_exactly_one_of_the_address_or_the_repository_name() -> None:
    clients = br.Clients(FakeSsm(), alb_with_dns())
    with pytest.raises(SystemExit) as neither:
        br.main(["publish", "--env", "dev", "--context", "oecalc"], clients, ENVIRON)
    assert neither.value.code == 2
    both = ["publish", "--env", "dev", "--context", "oecalc", "--dns-name", DNS, "--repo-name", REPO]
    with pytest.raises(SystemExit) as two:
        br.main(both, clients, ENVIRON)
    assert two.value.code == 2
