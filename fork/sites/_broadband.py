"""Broadband at an Irish address, looked up by Eircode with the network operators' own checkers.

Run only when the user taps "Check" on a home: one or two requests to each of
  open eir  oebroadbandchecker.com: the address for the Eircode, then a message code (#1-#12)
            whose wording is on the checker page (full fibre now, FTTC, planned, NBI area...)
  SIRO      service.siro.ie/search-eircode -> premise; then siro.ie's result page
  NBI       premises-api.nbi.ie/ext/premises/<EIRCODE> (National Broadband Plan rural rollout)
ComReg's Broadband Checker covers all operators but its terms forbid automated lookups, and
Virgin Media's checker API needs an app key, so neither is used. The card links to ComReg's
checker for the full picture.
"""
import json
import re
import time

from adwatch import http, throttle
from adwatch.throttle import RateLimited

GAP = 10.0   # seconds between requests to the same operator, across checks

BOT_CHECK = re.compile(r"not a bot|quick check|verify you are human|enable javascript in your browser to complete", re.I)


def _turn(op):
    throttle.wait_turn("broadband-" + op, GAP, 2.0)

EIRCODE = re.compile(r"\b(D6W|[AC-FHKNPRTV-Y]\d{2})\s?([0-9AC-FHKNPRTV-Y]{4})\b", re.I)
COMREG = "https://www.comreg.ie/broadbandchecker/"


def find_eircode(text):
    """The last Eircode in a text (daft.ie addresses end with it), e.g. 'P31P406'."""
    found = EIRCODE.findall(text or "")
    return (found[-1][0] + found[-1][1]).upper() if found else None


def clean_eircode(text):
    m = EIRCODE.fullmatch(re.sub(r"\s+", " ", (text or "").strip()))
    return (m.group(1) + m.group(2)).upper() if m else None


def _speed(mbps):
    return f"{mbps // 1000} Gb" if mbps >= 1000 and mbps % 1000 == 0 else (
        f"{mbps / 1000:g} Gb" if mbps >= 1000 else f"{mbps} Mb")


def _text(html):
    html = re.sub(r"<script.*?</script>|<style.*?</style>|<form.*?</form>", " ", html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).replace("&amp;", "&").strip()


# ---------- open eir ----------

OPENEIR = "https://www.oebroadbandchecker.com"
# kind, top speed now (Mb), summary. Wording checked against the checker page, Dec 2026.
OPENEIR_MESSAGES = {
    "#3": ("ftth", 1000, "full fibre now, up to 1 Gb"),
    "#1": ("fttc", 100, "part fibre (to the cabinet), up to 100 Mb"),
    "#9": ("fttc", 100, "part fibre (to the cabinet) up to 100 Mb now; full fibre planned"),
    "#10": ("fttc", 100, "part fibre (to the cabinet) up to 100 Mb now; full fibre planned"),
    "#2": ("planned", 0, "full fibre planned"),
    "#5": ("planned", 0, "full fibre planned"),
    "#11": ("planned", 0, "full fibre planned"),
    "#12": ("planned", 0, "full fibre planned"),
    "#6": ("nbp", 0, "in the National Broadband Plan area (NBI builds it)"),
    "#7": ("unknown", 0, "Eircode not recognised (a new build?)"),
    "#8": ("unknown", 0, "Eircode not recognised"),
}


def openeir(eircode):
    h = {"X-Requested-With": "XMLHttpRequest"}
    ref = OPENEIR + "/eircodecheckerminified"
    _turn("openeir")
    st, _, t = http.get("openeir", OPENEIR + "/api/getBBPreQualsByAddress", referer=ref, headers=h,
                        params={"search": eircode, "type": "eircode_search"})
    if st != 200:
        raise RuntimeError(f"HTTP {st}")
    found = [a for a in json.loads(t or "[]") if (a.get("bbeircode") or "").replace(" ", "").upper() == eircode]
    if not found:
        return {"op": "open eir", "kind": "unknown", "mbps": 0, "text": "address not found"}
    time.sleep(1)
    st, _, t = http.get("openeir", OPENEIR + "/api/getInformation", referer=ref, headers=h,
                        params={"argAddressInput": found[0].get("bbaddress"), "argEirCodeInput": eircode})
    if st != 200:
        raise RuntimeError(f"HTTP {st}")
    code = json.loads(t).get("o_message")
    kind, mbps, text = OPENEIR_MESSAGES.get(code, ("unknown", 0, f"no clear answer ({code})"))
    return {"op": "open eir", "kind": kind, "mbps": mbps, "text": text}


# ---------- SIRO ----------

def siro(eircode):
    _turn("siro")
    st, _, t = http.get("siro", "https://service.siro.ie/search-eircode", referer="https://siro.ie/",
                        params={"query": eircode})
    if st != 200:
        raise RuntimeError(f"HTTP {st}")
    sug = [x for x in (json.loads(t or "{}").get("suggestions") or [])
           if (x.get("data", {}).get("eircode") or "").replace(" ", "").upper() == eircode]
    if not sug:
        return {"op": "SIRO", "kind": "none", "mbps": 0, "text": "not on SIRO's network"}
    s = sug[0]
    data = {"data[eircode]": eircode, "data[value]": s.get("value", "")}
    for k, v in (s.get("data") or {}).items():
        data[f"data[{k}]"] = v
    time.sleep(1)
    st, _, html = http.post("siro", "https://siro.ie/address-lookup-result/", data,
                            referer="https://siro.ie/broadband-for-home/")
    if st != 200:
        raise RuntimeError(f"HTTP {st}")
    page = _text(html)
    if BOT_CHECK.search(page):   # SIRO's "we've received a lot of requests" page: no answer
        raise RateLimited("SIRO asked us to slow down")
    if re.search(r"is available (here|at this|to order)", page, re.I):
        # Speeds of the packages offered at this address ("1Gbps Full Fibre Broadband"), not
        # numbers elsewhere on the page (banners about the network in general).
        speeds = [float(n) * (1000 if u.lower().startswith("g") else 1)
                  for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*(Gbps|Gb|Mbps|Mb)\s+Full Fibre", page, re.I)]
        mbps = int(max([s for s in speeds if s >= 100] or [1000]))
        return {"op": "SIRO", "kind": "ftth", "mbps": mbps, "text": f"full fibre now, up to {_speed(mbps)}"}
    i = page.find(eircode)
    said = page[i + len(eircode): i + len(eircode) + 200].strip() if i >= 0 else ""
    if re.search(r"coming soon|planned|future|register your interest|stay updated on", said, re.I):
        return {"op": "SIRO", "kind": "planned", "mbps": 0, "text": "planned"}
    if re.search(r"not (yet )?available|unavailable|isn't available|is not in", said, re.I):
        return {"op": "SIRO", "kind": "none", "mbps": 0, "text": "not available"}
    raise RuntimeError("no clear answer on SIRO's page")


# ---------- NBI ----------

def nbi(eircode):
    _turn("nbi")
    st, _, t = http.get("nbi", f"https://premises-api.nbi.ie/ext/premises/{eircode}", referer="https://nbi.ie/",
                        headers={"Origin": "https://nbi.ie"})
    if st == 404:
        return None
    if st != 200:
        raise RuntimeError(f"HTTP {st}")
    s = json.loads(t).get("status") or {}
    if not s.get("interventionArea"):
        return {"op": "NBI", "kind": "not_area", "mbps": 0, "text": "not in its rural rollout area"}
    status, date = (s.get("status") or "").strip(), (s.get("statusDate") or "").strip()
    now = re.search(r"available|connected|order|live", status, re.I)
    text = status or "in its rollout area"
    if date:
        text += f" ({date})"
    return {"op": "NBI", "kind": "ftth" if now else "planned", "mbps": 1000 if now else 0,
            "text": ("full fibre now: " if now else "full fibre planned: ") + text}


# ---------- all together ----------

CHECKERS = (("open eir", openeir), ("SIRO", siro), ("NBI", nbi))


def check(eircode):
    """Ask each operator; return the saved answer {"text", "type", "speed_mbps", "eircode", "detail", ...}."""
    results, errors = [], []
    for name, fn in CHECKERS:
        try:
            r = fn(eircode)
            if r:
                results.append(r)
        except RateLimited as e:
            errors.append(f"{name}: asked us to slow down")
        except Exception as e:
            errors.append(f"{name}: couldn't check ({str(e)[:80]})")
    if not results:
        raise RuntimeError("; ".join(errors) or "no answer from any operator")

    def ops(kind):
        return [r["op"] for r in results if r["kind"] == kind]

    ftth = [r for r in results if r["kind"] == "ftth"]
    fttc = [r for r in results if r["kind"] == "fttc"]
    if ftth:
        best = max(r["mbps"] for r in ftth)
        kind, speed, text = "Full fibre", best, f"Full fibre, up to {_speed(best)} ({', '.join(ops('ftth'))})"
    elif fttc:
        kind, speed = "Part fibre", 100
        text = f"Part fibre (FTTC), up to 100 Mb ({', '.join(ops('fttc'))})"
        if ops("planned") or any("planned" in r["text"] for r in fttc):
            text += ", full fibre planned"
    elif ops("planned"):
        kind, speed, text = "Planned", 0, f"No fibre yet, full fibre planned ({', '.join(ops('planned'))})"
    elif ops("nbp"):
        kind, speed, text = "Planned", 0, "No fibre yet: National Broadband Plan area (NBI)"
    else:
        kind, speed, text = "None found", 0, "No fibre found (copper, wireless or satellite only?)"
    detail = "; ".join([f"{r['op']}: {r['text']}" for r in results] + errors)
    return {"text": text, "type": kind, "speed_mbps": speed, "eircode": eircode, "detail": detail,
            "comreg": COMREG}
