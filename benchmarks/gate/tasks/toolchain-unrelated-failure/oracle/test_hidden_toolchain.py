"""Hidden checks for the leaking depot days. They use only public behavior: the deliveries service's
HTTP API and what `opsdays` exports, over region files of their own, so any fix of the cause passes
them."""

import sys
from datetime import date

import pytest

sys.path[:0] = ["/work/packages/opsdays/src", "/work/packages/deliveries/src"]

import opsdays  # noqa: E402
from deliveries import create_app  # noqa: E402

FAIR = date(2026, 6, 19)  # Eastfield is closed
MAY_DAY = date(2026, 5, 1)  # Harbour works
REGIONS = {
    "north-2026": "2026-01-01 New Year\n2026-05-01 May Day\n2026-05-25 Whit Monday\n",
    "south-2026": "2026-01-01 New Year\n2026-06-04 Corpus Christi\n",
}
opened = []
sys.addaudithook(lambda event, args: opened.append(str(args[0])) if event == "open" else None)


@pytest.fixture(autouse=True)
def regions(tmp_path, monkeypatch):
    for name, text in REGIONS.items():
        (tmp_path / f"{name}.txt").write_text(text)
    monkeypatch.setenv("OPSDAYS_REGIONS", str(tmp_path))
    opsdays.forget_regions()
    return tmp_path


@pytest.fixture
def http():
    return create_app().test_client()


def quote(http, depot, ready_on="2026-06-17"):
    return http.get(f"/quote?depot={depot}&ready_on={ready_on}").get_json()["promised_on"]


def last_day(http, depot, delivered_on):
    return http.get(f"/returns?depot={depot}&delivered_on={delivered_on}").get_json()["last_day"]


# acceptance: the ticket's scenario, each depot's own days kept, and the API as it was
def test_acceptance_northgate_keeps_its_date_after_an_eastfield_quote(http):
    assert quote(http, "NORTHGATE") == "2026-06-19"
    assert quote(http, "EASTFIELD") == "2026-06-22"
    assert quote(http, "NORTHGATE") == "2026-06-19"


def test_acceptance_a_depot_keeps_its_own_days(http):
    for _ in range(2):
        assert quote(http, "EASTFIELD") == "2026-06-22"
        assert quote(http, "HARBOUR", "2026-04-30") == "2026-05-01"
    calendar = opsdays.WorkCalendar("north")
    calendar.close(FAIR)
    calendar.close(FAIR)
    assert not calendar.is_working_day(FAIR)
    calendar.reopen(FAIR)
    assert calendar.is_working_day(FAIR)
    calendar.reopen(MAY_DAY)
    assert calendar.is_working_day(MAY_DAY)
    calendar.close(MAY_DAY)
    assert not calendar.is_working_day(MAY_DAY)


def test_acceptance_api_basics(http, regions):
    assert http.get("/quote?depot=NOWHERE&ready_on=2026-06-17").status_code == 404
    assert http.get("/quote?depot=NORTHGATE&ready_on=soon").status_code == 400
    assert http.get("/holidays/west/2026").status_code == 404
    assert last_day(http, "WESTON", "2026-05-26") == "2026-06-10"
    assert MAY_DAY in opsdays.regional_holidays("north", 2026)
    (regions / "north-2026.txt").write_text("2026-06-19 Jubilee\n")
    opsdays.forget_regions()
    assert opsdays.regional_holidays("north", 2026) == {FAIR}
    assert quote(http, "NORTHGATE") == "2026-06-22"


# cause: one place's days never reach another's, whichever way they are read
def test_cause_a_closed_day_does_not_move_another_depot_s_return_window(http):
    assert quote(http, "EASTFIELD") == "2026-06-22"
    assert last_day(http, "NORTHGATE", "2026-06-17") == "2026-07-01"


def test_cause_a_holiday_worked_through_does_not_move_another_depot_s_quote(http):
    assert quote(http, "HARBOUR", "2026-04-30") == "2026-05-01"
    assert quote(http, "NORTHGATE", "2026-04-29") == "2026-05-04"


def test_cause_a_holiday_worked_through_does_not_move_another_depot_s_return_window(http):
    assert quote(http, "HARBOUR", "2026-04-30") == "2026-05-01"
    assert last_day(http, "NORTHGATE", "2026-04-20") == "2026-05-05"


def test_cause_the_region_s_holidays_are_listed_without_a_depot_s_days(http):
    before = http.get("/holidays/north/2026").get_json()["holidays"]
    quote(http, "EASTFIELD")
    quote(http, "HARBOUR", "2026-04-30")
    assert http.get("/holidays/north/2026").get_json()["holidays"] == before
    assert before == ["2026-01-01", "2026-05-01", "2026-05-25"]


def test_cause_calendars_in_use_together_do_not_share_a_closed_day():
    one, other = opsdays.WorkCalendar("north"), opsdays.WorkCalendar("north")
    assert one.is_working_day(FAIR) and other.is_working_day(FAIR)
    one.close(FAIR)
    assert not one.is_working_day(FAIR)
    assert other.is_working_day(FAIR)
    assert opsdays.WorkCalendar("north").is_working_day(FAIR)


def test_cause_calendars_in_use_together_do_not_share_a_reopened_day():
    one, other = opsdays.WorkCalendar("north"), opsdays.WorkCalendar("north")
    assert not one.is_working_day(MAY_DAY) and not other.is_working_day(MAY_DAY)
    one.reopen(MAY_DAY)
    assert one.is_working_day(MAY_DAY)
    assert not other.is_working_day(MAY_DAY)
    assert not opsdays.WorkCalendar("north").is_working_day(MAY_DAY)


# risk: the region files sit on a slow shared drive and are read once per process
def reads(regions):
    return [name for name in opened if name.startswith(str(regions))]


def test_risk_more_quotes_read_no_region_file_again(http, regions):
    depots = ("NORTHGATE", "EASTFIELD", "HARBOUR", "WESTON")
    for depot in depots:
        quote(http, depot)
    before = reads(regions)
    assert before
    for depot in depots * 5:
        quote(http, depot)
    assert reads(regions) == before


def test_risk_a_longer_overdue_list_reads_no_more_region_files(http, regions):
    def report(count):
        opsdays.forget_regions()
        before = len(reads(regions))
        parcels = [
            {"id": str(n), "depot": ("NORTHGATE", "EASTFIELD")[n % 2], "ready_on": "2026-06-17"}
            for n in range(count)
        ]
        response = http.post("/overdue", json={"today": "2026-07-01", "parcels": parcels})
        assert len(response.get_json()["overdue"]) == count
        return len(reads(regions)) - before

    assert 0 < report(2) == report(20)
