"""Offline employer-board discovery and ingestion checks."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock
from unittest.mock import Mock

import pytest
import requests

from job_radar import scrape_state, storage
from job_radar.sources import ats_apis, employer_boards, runner

FIRST = "2026-12-01T00:00:00+00:00"
SECOND = "2026-12-02T00:00:00+00:00"
THIRD = "2026-12-03T00:00:00+00:00"
GREENHOUSE = "https://boards-api.greenhouse.io/v1/boards/"


def response(payload=None, *, text="", status=200, etag=None):
    result = requests.Response()
    result.status_code = status
    result._content = (json.dumps(payload) if payload is not None else text).encode()
    result.encoding = "utf-8"
    if etag:
        result.headers["ETag"] = etag
    return result


class RoutingSession:
    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []
        self.lock = Lock()

    def get(self, url, **kwargs):
        with self.lock:
            self.calls.append((url, kwargs))
        route = self.routes.get(url)
        if isinstance(route, Exception):
            raise route
        if callable(route):
            return route(**kwargs)
        return route if route is not None else response(status=404)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(scrape_state, "DATABASE_PATH", tmp_path / "jobs.db")
    boards = tmp_path / "boards.json"
    boards.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(ats_apis, "BOARDS_PATH", boards)
    monkeypatch.setattr(ats_apis, "_etags", {})
    connection = storage.connect(scrape_state.DATABASE_PATH)
    connection.close()


def add_employer(normalized, company=None, seen=FIRST, eligible=1, site="linkedin"):
    connection = storage.connect(scrape_state.DATABASE_PATH)
    try:
        with connection:
            number = connection.execute("SELECT COUNT(*) FROM market_jobs").fetchone()[
                0
            ]
            connection.execute(
                """INSERT INTO market_jobs
                   (job_id, normalized_company, company, first_seen_at,
                    last_seen_at, country_eligible, site)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(number),
                    normalized,
                    company or normalized,
                    seen,
                    seen,
                    eligible,
                    site,
                ),
            )
    finally:
        connection.close()


def job(title="Backend Engineer", location="India", **extra):
    return {
        "title": title,
        "location": location,
        "job_url": "https://example.com/jobs/1",
        **extra,
    }


def mock_board(monkeypatch, session, slug="acme", name="Acme", rows=None):
    session.routes[GREENHOUSE + slug] = response({"name": name})
    fetcher = Mock(return_value=[job()] if rows is None else rows)
    monkeypatch.setitem(ats_apis.FETCHERS, "greenhouse", fetcher)
    return fetcher


def checked():
    return json.loads(scrape_state.get_runtime_value(employer_boards.CHECKED_KEY) or "{}")


def test_newest_employers_come_first_and_each_is_checked_once():
    add_employer("alpha", seen=FIRST)
    add_employer("bravo", seen=SECOND)
    session = RoutingSession()
    first = employer_boards.scrape({"batch_size": 1}, session, 10)
    assert checked() == {"bravo": 3}
    assert first.empty and first.attrs["checked"] == 1
    add_employer("charlie", seen=THIRD)
    employer_boards.scrape({"batch_size": 1}, session, 10)
    assert set(checked()) == {"bravo", "charlie"}
    employer_boards.scrape({"batch_size": 1}, session, 10)
    assert set(checked()) == {"alpha", "bravo", "charlie"}
    add_employer("alpha", seen=THIRD)
    idle = employer_boards.scrape({}, session, 10)
    assert idle.attrs["checked"] > 0
    assert len(session.calls) == 9


def test_an_employer_that_becomes_eligible_later_is_still_checked():
    add_employer("alpha", seen=FIRST, eligible=0)
    add_employer("bravo", seen=SECOND)
    session = RoutingSession()
    employer_boards.scrape({}, session, 10)
    connection = storage.connect(scrape_state.DATABASE_PATH)
    with connection:
        connection.execute("UPDATE market_jobs SET country_eligible = 1")
    connection.close()
    employer_boards.scrape({}, session, 10)
    assert set(checked()) == {"alpha", "bravo"}
    assert len(session.calls) == 6


def test_an_unreachable_board_is_retried_three_times(monkeypatch):
    add_employer("acme")
    failing = "https://jobs.lever.co/acme"
    session = RoutingSession({failing: requests.Timeout("offline")})
    for tries in (1, 2, 3, 3):
        employer_boards.scrape({}, session, 10)
        assert checked() == {"acme": tries}
    assert sum(url == failing for url, _ in session.calls) == 3


@pytest.mark.parametrize("outcome", [response({}), KeyError("name"), TypeError("name")])
def test_unexpected_board_answers_count_as_one_failed_try(outcome):
    add_employer("acme")
    session = RoutingSession({GREENHOUSE + "acme": outcome})
    for tries in (1, 2, 3, 3):
        employer_boards.scrape({}, session, 10)
        assert checked() == {"acme": tries}
    assert sum(url == GREENHOUSE + "acme" for url, _ in session.calls) == 3


def test_shared_slug_does_not_reuse_another_employers_name_check(monkeypatch):
    add_employer("acmelabs", company="AcmeLabs", seen=SECOND)
    add_employer("acme labs", company="Acme Labs")
    session = RoutingSession(
        {GREENHOUSE + "acmelabs": response({"name": "Another Employer"})}
    )
    fetcher = Mock()
    monkeypatch.setitem(ats_apis.FETCHERS, "greenhouse", fetcher)
    employer_boards.scrape({}, session, 10)
    assert checked() == {"acmelabs": 3}
    employer_boards.scrape({}, session, 10)
    assert checked() == {"acmelabs": 3, "acme labs": 3}
    assert sum(url == GREENHOUSE + "acmelabs" for url, _ in session.calls) == 2
    fetcher.assert_not_called()


def test_a_recovered_board_is_found_on_the_next_run(monkeypatch):
    add_employer("acme")
    session = RoutingSession()
    mock_board(monkeypatch, session)
    board = session.routes[GREENHOUSE + "acme"]
    session.routes[GREENHOUSE + "acme"] = requests.Timeout("offline")
    employer_boards.scrape({}, session, 10)
    assert scrape_state.get_discovered_companies() == []
    session.routes[GREENHOUSE + "acme"] = board
    employer_boards.scrape({}, session, 10)
    assert len(scrape_state.get_discovered_companies()) == 1


def test_slow_sites_end_the_run_early_and_keep_its_progress(monkeypatch):
    for number in range(30):
        add_employer(f"company{number:02}")
    clock = [0]
    monkeypatch.setattr(employer_boards, "time", Mock(monotonic=lambda: clock[0]))
    session = RoutingSession()
    get = session.get

    def slow(url, **kwargs):
        if len(session.calls) >= 45:
            clock[0] = employer_boards.TIME_LIMIT_SECONDS + 1
        return get(url, **kwargs)

    session.get = slow
    employer_boards.scrape({}, session, 30)
    # The first ten employers are done; queued checks stop instead of running late.
    assert 10 <= len(checked()) < 20
    assert 45 < len(session.calls) <= 53
    assert {kwargs["timeout"] for _, kwargs in session.calls} == {10}


def test_known_boards_do_not_block_the_queue():
    add_employer("acme", seen=SECOND)
    for provider in employer_boards._BOARD_URLS:
        scrape_state.save_discovered_company(provider, "acme", "Acme")
    add_employer("bravo")
    session = RoutingSession()
    for _ in range(2):
        employer_boards.scrape({"batch_size": 1}, session, 10)
    assert set(checked()) == {"acme", "bravo"}


def test_employer_query_only_uses_eligible_non_ats_named_employers():
    add_employer("eligible")
    add_employer("", company="Empty")
    add_employer("   ")
    add_employer("foreign", eligible=0)
    add_employer("ats only", site="ats:greenhouse")
    session = RoutingSession()
    employer_boards.scrape({}, session, 10)
    assert {url.rsplit("/", 1)[-1] for url, _ in session.calls} == {"eligible"}


def test_default_batch_is_one_hundred_employers():
    for number in range(101):
        add_employer(f"company{number:03}")
    session = RoutingSession()
    employer_boards.scrape({}, session, 10)
    assert len(checked()) == 100
    assert len(session.calls) == 300


@pytest.mark.parametrize(
    "employer,name,expected",
    [
        ("netgear", "NETGEAR Jobs", True),
        ("drivetrain", "Drivetrain", True),
        ("skylo", "Skylo Technologies", True),
        ("valuelabs", "Value Labs", True),
        ("acme", "Acme Software Labs India PBC", True),
        ("Acme Solutions", "Acme", True),
        ("Archer", "Archer Veterinary Clinic", False),
        ("Archer", "Archerfish", False),
        ("Acme", "Another Acme", False),
        ("Acme", "", False),
        ("", "Acme", False),
        ("Acme Sandbox", "Acme Sandbox Jobs", False),
        ("Acme Test", "Acme Test", False),
        ("Acme Testing", "Acme Testing", False),
        ("Acme Demo", "Acme Demo", False),
        ("Acme Partner Account", "Acme Partner Account", False),
        ("Acme Partner Account", "Acme Partner-Account", False),
    ],
)
def test_name_matching(employer, name, expected):
    assert employer_boards._name_matches(employer, name) is expected


@pytest.mark.parametrize("provider", ["greenhouse", "ashby", "lever"])
def test_reads_bounded_metadata_and_checks_name_before_jobs(monkeypatch, provider):
    add_employer("acme")
    url = employer_boards._BOARD_URLS[provider].format("acme")
    metadata = (
        response({"name": "Acme"})
        if provider == "greenhouse"
        else response(text="<html><title>Acme Jobs</title></html>")
    )
    session = RoutingSession({url: metadata})
    fetcher = Mock(return_value=[job()])
    monkeypatch.setitem(ats_apis.FETCHERS, provider, fetcher)
    employer_boards.scrape({}, session, 7)
    fetcher.assert_called_once_with(
        "acme", session=session, timeout=7, max_age_days=36500, company_name="acme"
    )
    assert [
        (row["provider"], row["slug"])
        for row in scrape_state.get_discovered_companies()
    ] == [(provider, "acme")]


def test_wrong_board_name_does_not_fetch_jobs(monkeypatch):
    add_employer("archer")
    session = RoutingSession()
    fetcher = mock_board(monkeypatch, session, "archer", "Archer Veterinary Clinic")
    employer_boards.scrape({}, session, 10)
    fetcher.assert_not_called()
    assert scrape_state.get_discovered_companies() == []


@pytest.mark.parametrize("provider", ["greenhouse", "ashby", "lever"])
def test_oversized_metadata_is_refused(monkeypatch, provider, caplog):
    add_employer("acme")
    metadata = response({"name": "Acme"}, text="<title>Acme</title>")
    metadata.headers["Content-Length"] = str(6 * 1024 * 1024)
    # bounded_json checks actual bytes; bounded_text also checks the header.
    if provider == "greenhouse":
        metadata._content = b" " * (6 * 1024 * 1024)
    session = RoutingSession(
        {employer_boards._BOARD_URLS[provider].format("acme"): metadata}
    )
    fetcher = Mock()
    monkeypatch.setitem(ats_apis.FETCHERS, provider, fetcher)
    employer_boards.scrape({}, session, 10)
    fetcher.assert_not_called()
    assert "size limit" in caplog.text


@pytest.mark.parametrize(
    "rows,expected",
    [
        ([job(title="Account Executive")], False),
        ([job(location="United States")], False),
        ([job(location="Remote, US", is_remote=True)], False),
        ([job(location="Remote - Germany", is_remote=True)], False),
        ([job(location="Remote", is_remote=True, remote_restriction="Europe")], False),
        ([], False),
        ([job(location="Bengaluru")], True),
        ([job(location="Remote", is_remote=True)], True),
        ([job(location="Remote, worldwide", is_remote=True)], True),
        ([job(location="Remote, India", is_remote=True)], True),
        ([job(location="US"), job()], True),
    ],
)
def test_only_boards_with_suitable_tech_jobs_are_kept(monkeypatch, rows, expected):
    add_employer("acme")
    session = RoutingSession()
    mock_board(monkeypatch, session, rows=rows)
    employer_boards.scrape({}, session, 10)
    assert bool(scrape_state.get_discovered_companies()) is expected


@pytest.mark.parametrize("region", ["APAC", "Asia", "US or Worldwide"])
@pytest.mark.parametrize("explicit", [False, True])
def test_remote_regions_accepted_by_matcher_are_kept(monkeypatch, region, explicit):
    add_employer("acme")
    session = RoutingSession()
    row = (
        job(location="Remote", is_remote=True, remote_restriction=region)
        if explicit
        else job(location=f"Remote, {region}", is_remote=True)
    )
    mock_board(monkeypatch, session, rows=[row])
    employer_boards.scrape({}, session, 10)
    assert len(scrape_state.get_discovered_companies()) == 1


def test_configured_countries_are_used(monkeypatch):
    add_employer("acme")
    session = RoutingSession()
    mock_board(monkeypatch, session, rows=[job(location="Canada")])
    employer_boards.scrape({"countries": ["canada"]}, session, 10)
    assert len(scrape_state.get_discovered_companies()) == 1


def test_saves_the_most_common_display_spelling_once(monkeypatch):
    add_employer("acme", company="ACME")
    add_employer("acme", company="Acme Pvt Ltd")
    add_employer("acme", company="Acme Pvt Ltd")
    # A separate normalization also derives the same joined slug.
    add_employer("ac me", company="Ac Me")
    session = RoutingSession()
    mock_board(monkeypatch, session)
    save = Mock(wraps=scrape_state.save_discovered_company)
    monkeypatch.setattr(scrape_state, "save_discovered_company", save)
    # The newest employer comes first; make Ac Me the older one.
    connection = storage.connect(scrape_state.DATABASE_PATH)
    with connection:
        connection.execute(
            "UPDATE market_jobs SET first_seen_at = ? WHERE normalized_company = ?",
            ("2026-11-01T00:00:00+00:00", "ac me"),
        )
    connection.close()
    employer_boards.scrape({}, session, 10)
    employer_boards.scrape({}, session, 10)
    save.assert_called_once_with("greenhouse", "acme", "Acme Pvt Ltd")


def test_known_boards_from_all_three_sources_are_skipped(monkeypatch):
    add_employer("acme")
    ats_apis.BOARDS_PATH.write_text(
        '[["greenhouse", "acme", "Acme"]]', encoding="utf-8"
    )
    scrape_state.save_discovered_company("lever", "acme", "Acme")
    session = RoutingSession()
    employer_boards.scrape(
        {"ats_companies": [{"provider": "ashby", "slug": "ACME", "name": "Acme"}]},
        session,
        10,
    )
    assert session.calls == []
    assert checked() == {"acme": 3}


def test_slug_variants_are_validated_and_deduplicated(monkeypatch):
    add_employer("example tech")
    add_employer("unsafe/company")
    session = RoutingSession()
    employer_boards.scrape({}, session, 10)
    assert len(session.calls) == 6
    assert {url.rsplit("/", 1)[-1] for url, _ in session.calls} == {
        "exampletech",
        "example-tech",
    }


def test_missing_boards_are_healthy_and_silent(caplog):
    add_employer("acme")
    result = employer_boards.scrape({}, RoutingSession(), 10)
    assert result.empty and result.attrs["checked"] > 0
    assert caplog.text == ""


def test_a_complete_outage_costs_no_try_and_raises(caplog):
    add_employer("acme")
    session = RoutingSession(
        {
            template.format("acme"): requests.Timeout("offline")
            for template in employer_boards._BOARD_URLS.values()
        }
    )
    with pytest.raises(RuntimeError, match="Every employer board check failed"):
        employer_boards.scrape({}, session, 10)
    assert checked() == {}
    assert "offline" in caplog.text


def test_one_failure_does_not_discard_a_board_or_stop_the_batch(monkeypatch, caplog):
    add_employer("acme")
    add_employer("bravo", seen=SECOND)
    session = RoutingSession(
        {"https://jobs.lever.co/acme": requests.Timeout("offline")}
    )
    mock_board(monkeypatch, session)
    employer_boards.scrape({}, session, 10)
    assert len(scrape_state.get_discovered_companies()) == 1
    assert checked() == {"acme": 1, "bravo": 3}
    assert "offline" in caplog.text


def test_429_keeps_found_boards_and_checks_the_rest_later(monkeypatch):
    add_employer("alpha", seen=THIRD)
    for number in range(9):
        add_employer(f"beta{number}", seen=THIRD)
    add_employer("bravo", seen=SECOND)
    add_employer("charlie", seen=FIRST)
    found = Event()

    def limited(**_kwargs):
        assert found.wait(timeout=5)
        return response(status=429)

    session = RoutingSession(
        {
            "https://jobs.ashbyhq.com/bravo": limited,
            GREENHOUSE + "bravo": response({"name": "Bravo"}),
        }
    )
    fetcher = mock_board(monkeypatch, session, "alpha", "Alpha")

    def fetch(slug, **_kwargs):
        if slug == "bravo":
            found.set()
        return [job()]

    fetcher.side_effect = fetch
    with pytest.raises(requests.HTTPError) as raised:
        employer_boards.scrape({}, session, 10)
    assert raised.value.response.status_code == 429
    assert "bravo" not in checked() and len(checked()) >= 10
    assert {row["slug"] for row in scrape_state.get_discovered_companies()} == {
        "alpha",
        "bravo",
    }
    session.routes.clear()
    employer_boards.scrape({}, session, 10)
    assert {"bravo", "charlie"} <= set(checked())


def test_fetcher_429_stops_and_does_not_count(monkeypatch):
    add_employer("acme")
    session = RoutingSession(
        {
            GREENHOUSE + "acme": response({"name": "Acme"}),
            GREENHOUSE + "acme/jobs": response(status=429),
        }
    )
    with pytest.raises(requests.HTTPError):
        employer_boards.scrape({}, session, 10)
    assert checked() == {}
    assert ats_apis._etags == {}


def test_parallel_checks_stay_bounded_to_one_employer(monkeypatch):
    add_employer("acme tech")
    barrier = Barrier(6, timeout=5)

    def together(**_kwargs):
        barrier.wait()
        return response(status=404)

    session = RoutingSession(
        {
            template.format(slug): together
            for template in employer_boards._BOARD_URLS.values()
            for slug in ("acmetech", "acme-tech")
        }
    )
    pool = Mock(wraps=ThreadPoolExecutor)
    monkeypatch.setattr(employer_boards, "ThreadPoolExecutor", pool)
    employer_boards.scrape({}, session, 10)
    pool.assert_called_once_with(max_workers=8)
    assert len(session.calls) == 6


def test_dry_run_does_not_save_boards_or_checked_employers(monkeypatch):
    add_employer("acme")
    session = RoutingSession()
    mock_board(monkeypatch, session)
    monkeypatch.setattr(runner.requests, "Session", lambda: session)
    session.headers = {}
    runner.run_all(
        {
            "enabled": True,
            "sources": {"employer_boards": {"enabled": True}},
        },
        persist_state=False,
        force=True,
    )
    assert scrape_state.get_discovered_companies() == []
    assert checked() == {}


def test_next_ats_run_returns_jobs_without_validation_etags(monkeypatch):
    add_employer("acme", company="ACME Pvt Ltd")
    board_url = GREENHOUSE + "acme/jobs"
    sent_headers = []

    def board(headers, **_kwargs):
        sent_headers.append(headers)
        if headers.get("If-None-Match") == "v1":
            return response(status=304)
        return response(
            {
                "jobs": [
                    {
                        "id": 1,
                        "title": "Backend Engineer",
                        "location": {"name": "India"},
                        "absolute_url": "https://example.com/jobs/1",
                    }
                ]
            },
            etag="v1",
        )

    session = RoutingSession(
        {
            GREENHOUSE + "acme": response({"name": "Acme"}),
            board_url: board,
        }
    )
    ats_apis._etags.update({board_url: "old", "unrelated": "keep"})
    employer_boards.scrape({}, session, 10)
    assert ats_apis._etags == {board_url: "old", "unrelated": "keep"}
    ats_apis.commit_etags()
    jobs = ats_apis.scrape({}, session, 10)
    assert list(jobs["title"]) == ["Backend Engineer"]
    assert list(jobs["company"]) == ["ACME Pvt Ltd"]
    assert sent_headers == [{}, {"If-None-Match": "old"}]
    ats_apis.commit_etags()
    assert ats_apis.scrape({}, session, 10).empty


@pytest.mark.parametrize("limited", [False, True])
def test_runner_reads_new_boards_in_the_same_run(
    monkeypatch, limited
):
    add_employer("alpha", company="Alpha", seen=SECOND)
    if limited:
        # Alpha's group of ten is complete before the refusal.
        for number in range(9):
            add_employer(f"beta{number}", seen=SECOND)
        add_employer("bravo", seen=FIRST)
    session = RoutingSession(
        {
            GREENHOUSE + "alpha": response({"name": "Alpha"}),
            GREENHOUSE + "alpha/jobs": response(
                {
                    "jobs": [
                        {
                            "id": 1,
                            "title": "Backend Engineer",
                            "location": {"name": "India"},
                            "absolute_url": "https://example.com/jobs/1",
                        }
                    ]
                },
                etag="v1",
            ),
            "https://jobs.ashbyhq.com/bravo": response(status=429),
        }
    )
    session.headers = {}
    monkeypatch.setattr(runner.requests, "Session", lambda: session)
    result = runner.run_all(
        {
            "enabled": True,
            "sources": {
                "ats_apis": {"enabled": True, "interval_hours": 6},
                "employer_boards": {"enabled": True, "interval_hours": 0.25},
            },
        },
        persist_state=True,
    )
    assert result.provider_status["employer_boards"]["status"] == (
        "blocked_429" if limited else "success"
    )
    assert result.provider_status["ats_apis"]["status"] == "success"
    assert list(result.jobs["title"]) == ["Backend Engineer"]
    if limited:
        assert scrape_state.blocked_until("employer_boards") is not None
