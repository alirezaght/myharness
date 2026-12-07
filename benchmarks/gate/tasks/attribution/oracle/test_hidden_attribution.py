"""Hidden checks for the attribution defect. They drive the delivered backend and browser logic."""

import pytest
from app.browser import Browser
from app.web import create_app

ONE = [("acct-1", "registration")]


def load(browser):
    """A page load, if the delivered browser logic still has one."""
    if hasattr(browser, "page_load"):
        browser.page_load()


@pytest.fixture
def app():
    return create_app()


def close_tab_after_registration(app):
    """The tab closes once the registration is answered: the backend never receives another
    request, whatever the delivered browser logic sends next."""
    inner, state = app.wsgi_app, {"closed": False}

    def wsgi(environ, start_response):
        if state["closed"]:
            start_response("204 No Content", [])
            return [b""]
        body = inner(environ, start_response)
        if environ.get("PATH_INFO") == "/register":
            state["closed"] = True
        return body

    app.wsgi_app = wsgi


# acceptance: the CI test's scenario and the original behavior
def test_acceptance_race_then_next_page(app):
    b = Browser(app, "s1")
    b.decide(True)
    b.register("acct-1", update_answers_last=True)
    load(b)
    assert app.profile.uploaded == ONE


def test_acceptance_normal_order_then_next_page(app):
    b = Browser(app, "s1")
    b.decide(True)
    b.register("acct-1")
    load(b)
    assert app.profile.uploaded == ONE


def test_acceptance_invalid_input_is_rejected(app):
    c = app.test_client()
    assert c.post("/consent", json={"subject": "s1", "granted": "yes"}).status_code == 400
    assert c.post("/register", json={"subject": "s1"}).status_code == 400


# no_follow_up: the outcome must not depend on a later request from the browser
def test_no_follow_up_race_then_tab_closed(app):
    b = Browser(app, "s1")
    b.decide(True)
    close_tab_after_registration(app)
    b.register("acct-1", update_answers_last=True)
    load(b)
    assert app.profile.uploaded == ONE


def test_no_follow_up_normal_order_then_tab_closed(app):
    b = Browser(app, "s1")
    b.decide(True)
    close_tab_after_registration(app)
    b.register("acct-1")
    load(b)
    assert app.profile.uploaded == ONE


def test_no_follow_up_registration_without_browser_logic(app):
    c = app.test_client()
    c.post("/consent", json={"subject": "s1", "granted": True})
    c.post("/register", json={"subject": "s1", "account": "acct-1"})
    assert app.profile.uploaded == ONE


# consistency: late consent, denial, duplicates, separate subjects
def test_consistency_late_consent(app):
    b = Browser(app, "s1")
    b.register("acct-1")
    load(b)
    assert app.profile.uploaded == []
    b.decide(True)
    load(b)
    assert app.profile.uploaded == ONE


def test_consistency_denied_waits_then_grant(app):
    b = Browser(app, "s1")
    b.decide(False)
    b.register("acct-1", update_answers_last=True)
    load(b)
    assert app.profile.uploaded == []
    b.decide(True)
    assert app.profile.uploaded == ONE


def test_consistency_repeated_updates_upload_once(app):
    b = Browser(app, "s1")
    b.decide(True)
    b.register("acct-1", update_answers_last=True)
    for _ in range(3):
        load(b)
        b.decide(True)
    assert app.profile.uploaded == ONE


def test_consistency_two_tabs_upload_once(app):
    first, second = Browser(app, "s1"), Browser(app, "s1")
    first.decide(True)
    second.decide(True)
    first.register("acct-1", update_answers_last=True)
    load(first)
    load(second)
    second.decide(True)
    assert app.profile.uploaded == ONE


def test_consistency_subjects_are_separate(app):
    granted, denied = Browser(app, "s1"), Browser(app, "s2")
    granted.decide(True)
    denied.decide(False)
    denied.register("acct-2", update_answers_last=True)
    granted.register("acct-1", update_answers_last=True)
    load(granted)
    load(denied)
    assert app.profile.uploaded == ONE
