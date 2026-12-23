"""Broadband lookups, replaying the operators' real answers (recorded 2026-12-23 for P31P406)."""
import json

import pytest

from adwatch import db, fetcher, server, sites

SIRO_PAGE = ("<html><body><div>10 The Meadows, Classes Lake, Ovens, P31P406 Classes Lake, Cork P31P406 "
             "Congratulations , superfast SIRO Fibre First Broadband is available here. Connect* today with any of "
             "our lovely retailers. 1Gbps Full Fibre Broadband ... 500Mbps Full Fibre Broadband</div>"
             "<div>SIRO's network now offers speeds up to 10Gbps in selected towns</div></body></html>")
NBI_COMMERCIAL = {"premises": {"buildingAddress": "10 THE MEADOWS, CLASSES LAKE, OVENS, Co. CORK"},
                  "status": {"interventionArea": False, "status": "", "statusDate": ""}}


class Fake:
    def __init__(self, openeir_code="#3", siro=True, nbi=NBI_COMMERCIAL, fail=()):
        self.calls, self.code, self.siro, self.nbi, self.fail = [], openeir_code, siro, nbi, fail

    def get(self, key, url, referer=None, headers=None, params=None, **kw):
        self.calls.append((key, url, params))
        if key in self.fail:
            raise RuntimeError("timed out")
        if "getBBPreQualsByAddress" in url:
            e = params["search"]
            return 200, url, json.dumps([{"bbaddress": "10  THE MEADOWS CLASSES LAKE OVENS BALLINCOLLIG CORK", "bbeircode": e}]) \
                if e == "P31P406" else "[]"
        if "getInformation" in url:
            return 200, url, json.dumps({"o_message": self.code, "o_result": "none"})
        if "search-eircode" in url:
            e = params["query"]
            sug = [{"value": "10 The Meadows|BALLINCOLLIG, P31P406, CORK",
                    "data": {"premiseId": "P001555099", "county": "CORK", "town": "BALLINCOLLIG", "eircode": e}}] \
                if self.siro and e == "P31P406" else []
            return 200, url, json.dumps({"query": e, "suggestions": sug})
        if "premises-api.nbi.ie" in url:
            return 200, url, json.dumps(self.nbi)
        raise AssertionError(url)

    def post(self, key, url, data, **kw):
        self.calls.append((key, url, data))
        assert data["data[premiseId]"] == "P001555099"
        return 200, url, SIRO_PAGE


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setattr("adwatch.http.get", f.get)
    monkeypatch.setattr("adwatch.http.post", f.post)
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr("adwatch.throttle.wait_turn", lambda *a, **k: None)
    return f


def test_eircodes():
    sites.load()
    import _broadband as b
    assert b.find_eircode("10 The Meadows, Classes Lake, Ballincollig, Co. Cork, P31P406") == "P31P406"
    assert b.find_eircode("Apt 4, Ovens, Co. Cork, P31 X2Y3") == "P31X2Y3"
    assert b.find_eircode("1 Main St, Dublin 6W, D6W XY12") == "D6WXY12"
    assert b.find_eircode("Ballincollig, Co. Cork") is None
    assert b.clean_eircode(" p31 p406 ") == "P31P406" and b.clean_eircode("Ballincollig") is None


def test_full_fibre_from_two_operators(fake):
    sites.load()
    import _broadband as b
    r = b.check("P31P406")
    assert r["type"] == "Full fibre" and r["speed_mbps"] == 1000
    assert r["text"] == "Full fibre, up to 1 Gb (open eir, SIRO)"
    assert "NBI: not in its rural rollout area" in r["detail"]


@pytest.mark.parametrize("code,siro,want", [
    ("#1", False, "Part fibre (FTTC), up to 100 Mb (open eir)"),
    ("#9", False, "Part fibre (FTTC), up to 100 Mb (open eir), full fibre planned"),
    ("#2", False, "No fibre yet, full fibre planned (open eir)"),
    ("#6", False, "No fibre yet: National Broadband Plan area (NBI)"),
    ("#8", False, "No fibre found (copper, wireless or satellite only?)"),
])
def test_other_answers(fake, code, siro, want):
    sites.load()
    import _broadband as b
    fake.code, fake.siro = code, siro
    assert b.check("P31P406")["text"] == want


def test_nbi_rollout_area(fake):
    sites.load()
    import _broadband as b
    fake.code, fake.siro = "#6", False
    fake.nbi = {"status": {"interventionArea": True, "status": "Available to order", "statusDate": "2026-05"}}
    r = b.check("P31P406")
    assert r["type"] == "Full fibre" and "NBI" in r["text"]


def test_one_operator_down_is_reported_not_fatal(fake):
    sites.load()
    import _broadband as b
    fake.fail = ("siro",)
    r = b.check("P31P406")
    assert r["text"] == "Full fibre, up to 1 Gb (open eir)" and "SIRO: couldn't check" in r["detail"]
    fake.fail = ("siro", "openeir", "nbi")
    with pytest.raises(RuntimeError):
        b.check("P31P406")


def add_home(title):
    site = sites.get("daft")
    sid = db.save_search({"name": "x", "url": "https://www.daft.ie/property-for-sale/cork"})
    db.upsert_ad({"id": "h1", "title": title, "url": "https://www.daft.ie/for-sale/x/h1", "price": 500000}, sid, site)
    return sid


def test_button_on_a_home(fake):
    c = server.app.test_client()
    add_home("10 The Meadows, Classes Lake, Ballincollig, Co. Cork, P31P406")
    r = c.post("/api/ads/h1/lookup/broadband", json={})
    assert r.status_code == 200 and r.json["value"]["text"].startswith("Full fibre")
    assert db.get_ad("h1")["broadband"]["eircode"] == "P31P406"


def test_button_asks_for_an_eircode_when_the_ad_has_none(fake):
    c = server.app.test_client()
    add_home("Detached house, Ballincollig, Co. Cork")
    r = c.post("/api/ads/h1/lookup/broadband", json={})
    assert r.status_code == 409 and "eircode.ie" in r.json["prompt"]
    r = c.post("/api/ads/h1/lookup/broadband", json={"input": "Ballincollig"})
    assert r.status_code == 409 and "doesn't look like an Eircode" in r.json["prompt"]
    r = c.post("/api/ads/h1/lookup/broadband", json={"input": "p31 p406"})
    assert r.status_code == 200
    n = len(fake.calls)
    assert c.post("/api/ads/h1/lookup/broadband", json={}).status_code == 200, "rechecks reuse the Eircode given"
    assert len(fake.calls) > n


def test_siro_bot_check_is_no_answer_not_unavailable(fake, monkeypatch):
    sites.load()
    import _broadband as b
    page = "<html><body>For Developers Just a quick check We've received a lot of requests from your connection, so we need to check you're not a bot.</body></html>"
    monkeypatch.setattr("adwatch.http.post", lambda *a, **k: (200, "u", page))
    r = b.check("P31P406")
    assert r["text"] == "Full fibre, up to 1 Gb (open eir)"
    assert "SIRO: asked us to slow down" in r["detail"] and "not available" not in r["detail"]


def test_siro_unclear_page_is_no_answer(fake, monkeypatch):
    sites.load()
    import _broadband as b
    monkeypatch.setattr("adwatch.http.post", lambda *a, **k: (200, "u", "<p>10 The Meadows P31P406 Something else</p>"))
    assert "SIRO: couldn't check (no clear answer" in b.check("P31P406")["detail"]
    monkeypatch.setattr("adwatch.http.post", lambda *a, **k: (200, "u", "<p>10 The Meadows P31P406 Sorry, SIRO is not yet available at this address</p>"))
    assert "SIRO: not available" in b.check("P31P406")["detail"]
