"""Offline regression tests for shared job filtering."""

from datetime import datetime, timedelta, timezone

import pytest

from job_radar import job_filters, storage


@pytest.mark.parametrize(
    "filters, message",
    [
        ([], "object"),
        ({"extra": 1}, "unknown"),
        ({"q": 1}, "q"),
        ({"q": "x" * 501}, "q"),
        ({"sources": "ats"}, "sources"),
        ({"sources": [""]}, "sources"),
        ({"sources": ["a"] * 41}, "sources"),
        ({"skills": ["invented_skill"]}, "canonical"),
        ({"work": "hybrid"}, "work"),
        ({"min_fit": -1}, "min_fit"),
        ({"min_fit": True}, "min_fit"),
        ({"min_fit": 101}, "min_fit"),
        ({"max_years": 61}, "max_years"),
        ({"max_years": "3"}, "max_years"),
        ({"days": 0}, "days"),
        ({"days": 366}, "days"),
        ({"has_salary": 1}, "boolean"),
    ],
)
def test_invalid_filters_have_clear_errors(filters, message):
    with pytest.raises(ValueError, match=message):
        job_filters.normalize(filters)


def test_normalization_and_query_decoding():
    assert job_filters.normalize(
        {
            "q": "  Python   engineer ",
            "sources": ["ATS", "ats"],
            "skills": ["Python", "python"],
            "min_fit": 0,
        }
    ) == {"q": "Python engineer", "sources": ["ats"], "skills": ["python"]}
    assert job_filters.normalize({"q": " ", "sources": [], "skills": []}) == {}
    assert job_filters.from_query(
        {
            "source": ["ats", "linkedin"],
            "skill": ["python"],
            "days": ["30"],
            "max_years": ["0"],
            "has_salary": ["0"],
            "sort": ["newest"],
        }
    ) == {
        "sources": ["ats", "linkedin"],
        "skills": ["python"],
        "days": 30,
        "max_years": 0,
        "has_salary": False,
    }
    assert job_filters.normalize({"min_fit": 100, "max_years": 60, "days": 365})
    for query in ({"days": ["oops"]}, {"q": ["one", "two"]}, {"has_salary": ["yes"]}):
        with pytest.raises(ValueError):
            job_filters.from_query(query)


@pytest.fixture
def jobs(tmp_path):
    connection = storage.connect(tmp_path / "jobs.db")
    now = datetime.now(timezone.utc)
    for job_id, title, site, remote, years, salary, days in [
        ("one", "Python 100%_Ready", "ats:lever", 1, 3, 80, 1),
        ("two", "Python 100xxReady", "linkedin", 0, None, None, 1),
        ("three", "Backend Engineer", "ats:ashby", 1, 7, None, 40),
    ]:
        connection.execute(
            """INSERT INTO market_jobs(job_id,title,company,city,description,site,
                   is_remote,required_experience,min_amount,first_seen_at,
                   last_seen_at,matched,country_eligible,match_score)
               VALUES (?,?, 'Cloudbracken', 'Pune', 'APIs with Python and SQL',
                       ?,?,?,?,?,?,1,1,10)""",
            (
                job_id,
                title,
                site,
                remote,
                years,
                salary,
                (now - timedelta(days=days)).isoformat(),
                now.isoformat(),
            ),
        )
    for job_id, skill in [("one", "python"), ("one", "sql"), ("two", "python")]:
        connection.execute(
            """INSERT INTO job_requirements(job_id,normalized_term,category,
                   requirement_type,confidence,evidence_excerpt,extractor_version)
               VALUES (?,?,'language','mentioned',1,'fixture',4)""",
            (job_id, skill),
        )
    yield connection
    connection.close()


def find(jobs, filters):
    sql, params = job_filters.where(filters)
    return [
        row[0]
        for row in jobs.execute(
            f"SELECT m.job_id FROM market_jobs m WHERE {sql} ORDER BY m.job_id", params
        )
    ]


def test_words_match_all_fields_and_literal_wildcards(jobs):
    assert find(jobs, {"q": "pYtHoN cloudbracken PUNE APIs"}) == ["one", "three", "two"]
    assert find(jobs, {"q": "100%_Ready"}) == ["one"]
    assert find(jobs, {"q": "%' OR 1=1 --"}) == []
    assert find(jobs, {"sources": ["ats' OR 1=1 --"]}) == []
    assert find(jobs, {"q": "Python absentword"}) == []
    assert jobs.execute("SELECT COUNT(*) FROM market_jobs").fetchone()[0] == 3


def test_every_filter_and_skills_use_extracted_requirements_only(jobs):
    assert find(jobs, {"sources": ["ats"]}) == ["one", "three"]
    assert find(jobs, {"sources": ["ats:ashby", "linkedin"]}) == ["three", "two"]
    assert find(jobs, {"work": "onsite"}) == ["two"]
    assert find(jobs, {"work": "remote", "max_years": 3}) == ["one"]
    assert find(jobs, {"max_years": 0}) == ["two"]
    assert find(jobs, {"has_salary": True}) == ["one"]
    assert find(jobs, {"has_salary": False}) == ["three", "two"]
    assert find(jobs, {"days": 30}) == ["one", "two"]
    assert find(jobs, {"min_fit": 11}) == []
    assert find(jobs, {"skills": ["python", "sql"]}) == ["one"]
    assert find(jobs, {"skills": ["python"]}) == ["one", "two"]


def test_search_uses_trusted_legacy_fallback_columns(jobs):
    sql, params = job_filters.where(
        {"q": "Legacy Nimbus"},
        text_columns=(
            "COALESCE(m.title,s.title)",
            "COALESCE(m.company,s.company)",
            "m.city",
            "m.description",
        ),
    )
    jobs.execute(
        "INSERT INTO seen_jobs(job_id,title,company) VALUES ('old','Legacy','Nimbus')"
    )
    assert (
        jobs.execute(
            "SELECT s.job_id FROM seen_jobs s LEFT JOIN market_jobs m "
            f"ON m.job_id=s.job_id WHERE {sql}",
            params,
        ).fetchone()[0]
        == "old"
    )
