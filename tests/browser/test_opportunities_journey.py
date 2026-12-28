"""The advisory opportunity view renders real seeded evidence in the browser."""

import pytest

from browser.support import call

pytest.importorskip("playwright.sync_api")


def test_opportunities_page_loads_seeded_runs_and_scopes_empty_agent(journey_server, page):
    base = journey_server
    evidence = call(base, "GET", "/opportunities")["data"]
    assert evidence["available"] is True
    assert evidence["selection"]["selected_recent_runs"] > 0
    assert evidence["selection"]["declared_rule_file"] is False

    page.goto(base + "/app/opportunities")
    page.get_by_role("heading", name="Opportunities").wait_for()
    page.get_by_text("No path here is verified or approved for execution.").wait_for()
    assert "finalized runs selected" in page.locator("#main").inner_text()
    page.get_by_role("button", name="Refresh").click()
    page.get_by_text("No path here is verified or approved for execution.").wait_for()

    page.goto(base + "/app/opportunities?agent=no-such-agent")
    page.get_by_text("0 of 0 finalized runs selected").wait_for()
    page.get_by_text("No request paths yet").wait_for()
    assert not page.problems
