#!/usr/bin/env python3
"""ClauseClaus — a personal agent that reads your contracts in Box before
they auto-renew and bite. Runs on a Fly.io Sprite; Box access goes through
the Sprites connector gateway, so the Box token never enters the Sprite.
Stdlib only: no pip installs, tiny footprint for the $1 credit.
"""
import json, os, re, sys, urllib.request, urllib.error, uuid
from datetime import date, timedelta, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = int(os.environ.get("PORT", "8080"))
BOX_GATEWAY_URL = os.environ.get("BOX_GATEWAY_URL", "").rstrip("/")

# ---------------------------------------------------------------- analyzer
MONTHS = {m: i + 1 for i, m in enumerate(
    ["january","february","march","april","may","june","july","august",
     "september","october","november","december"])}
for _m in list(MONTHS): MONTHS[_m[:3]] = MONTHS[_m]

DATE_RES = [
    re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"),
    re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b"),
    re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", re.I),
    re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+(\d{4})\b", re.I),
]

def _mk(y, m, d):
    try: return date(int(y), int(m), int(d))
    except ValueError: return None

def find_dates(text):
    out = []
    for i, rx in enumerate(DATE_RES):
        for m in rx.finditer(text):
            g = m.groups()
            if i == 0: dt = _mk(g[0], g[1], g[2])
            elif i == 1: dt = _mk(g[2], g[0], g[1])
            elif i == 2: dt = _mk(g[2], MONTHS[g[0].lower()[:3]], g[1])
            else: dt = _mk(g[2], MONTHS[g[1].lower()[:3]], g[0])
            if dt: out.append({"date": dt, "span": m.span(), "raw": m.group(0)})
    out.sort(key=lambda x: x["span"][0])
    seen, ded = set(), []
    for d in out:
        if d["span"] not in seen: seen.add(d["span"]); ded.append(d)
    return ded

def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.;])\s+|\n+", text) if s.strip()]

def pick(sent_list, *keys):
    for s in sent_list:
        low = s.lower()
        if any(k in low for k in keys): return s
    return None

def analyze(text, name="contract.txt", today=None):
    today = today or date.today()
    sents = sentences(text)
    low = text.lower()
    dates = find_dates(text)
    # renewal date: date nearest a renewal/expiry keyword, else latest future date
    renewal, renewal_ev = None, None
    for d in dates:
        ctx = low[max(0, d["span"][0]-140):d["span"][1]+60]
        if any(k in ctx for k in ("renew", "expir", "anniversary", "term ends", "ends on", "until")):
            if renewal is None or d["date"] > renewal:
                renewal, renewal_ev = d["date"], d["raw"]
    if renewal is None and dates:
        fut = [d for d in dates if d["date"] >= today]
        renewal = (max(fut, key=lambda d: d["date"]) if fut else max(dates, key=lambda d: d["date"]))["date"]
    auto = bool(re.search(r"auto[- ]?renew|automatically renew|renews automatically|successive (?:one[- ]year |annual )?terms?", low)) \
        and not re.search(r"(does not|do not|will not|never|no)\s+auto[- ]?renew", low)
    notice_days, notice_ev = None, None
    m = re.search(r"(?:at least|minimum of|no less than|within)?\s*(\d{1,3})\s*(?:calendar\s*)?days?(?:'|’)?\s*(?:prior\s*)?(?:written\s*)?notice", low)
    if not m: m = re.search(r"notice[^.]{0,60}?(\d{1,3})\s*days", low)
    if m:
        notice_days = int(m.group(1))
        notice_ev = pick(sents, "notice")
    money = re.findall(r"(?:US\$|\$|USD\s?|Rp\s?|€|£)\s?([\d][\d,]*(?:\.\d{2})?)", text)
    amounts = sorted({float(a.replace(",", "")) for a in money if float(a.replace(",", "")) > 0}, reverse=True)
    price_ev = pick(sents, "$", "fee", "per month", "per year", "annually", "monthly")
    hike = pick(sents, "increase", "adjust the price", "price change", "may raise", "uplift")
    term_fee = pick(sents, "early termination fee", "termination fee", "cancellation fee", "liquidated")
    lockin = pick(sents, "minimum term", "initial term", "commitment", "non-cancellable", "non-refundable")
    cancel_how = pick(sents, "to cancel", "cancellation", "terminate by", "notice of termination", "non-renewal")
    party = None
    pm = re.search(r"(?:between|with|provider[:\s]+|company[:\s]+)\s+([A-Z][A-Za-z0-9&.,'’\- ]{2,48}?)(?:\s*\(|,|\.| and\b| for\b)", text)
    if pm: party = pm.group(1).strip(" ,.")
    cancel_by = renewal - timedelta(days=notice_days) if (renewal and notice_days is not None) else None
    days_left = (cancel_by - today).days if cancel_by else None
    # risk score 0-100, explainable
    score, reasons = 0, []
    if auto: score += 30; reasons.append("Auto-renews without asking you (+30)")
    if notice_days and notice_days >= 60: score += 20; reasons.append(f"Long notice window: {notice_days} days (+20)")
    elif notice_days and notice_days >= 30: score += 12; reasons.append(f"Notice window: {notice_days} days (+12)")
    if hike: score += 15; reasons.append("Provider may raise the price (+15)")
    if term_fee: score += 15; reasons.append("Early-termination / cancellation fee (+15)")
    if lockin: score += 10; reasons.append("Minimum-term / non-refundable lock-in (+10)")
    if days_left is not None and days_left < 0: score += 10; reasons.append("Cancel-by date already passed (+10)")
    elif days_left is not None and days_left <= 14: score += 10; reasons.append("Cancel-by date within 14 days (+10)")
    score = min(score, 100)
    verdict = ("TRAPPED" if score >= 70 else "WATCH IT" if score >= 45
               else "MANAGEABLE" if score >= 20 else "FRIENDLY")
    if days_left is not None and days_left < 0 and auto: verdict = "TRAPPED"
    findings = []
    def add(kind, title, evidence):
        if evidence: findings.append({"kind": kind, "title": title, "evidence": evidence[:320]})
    if auto: add("danger", "Auto-renewal clause", pick(sents, "auto", "automatically renew", "successive"))
    add("warn", "Notice period", notice_ev)
    add("warn", "Price / fees", price_ev)
    add("danger", "Price can increase", hike)
    add("danger", "Termination fee", term_fee)
    add("warn", "Lock-in", lockin)
    add("info", "How to cancel", cancel_how)
    # money at stake: largest recurring amount annualised when monthly, else as-is
    exposure = None
    mm = re.search(r"(?:US\$|\$|USD\s?|Rp\s?|€|£)\s?([\d][\d,]*(?:\.\d{2})?)\s*(?:per month|monthly|/mo\b)", text, re.I)
    if mm:
        exposure = round(float(mm.group(1).replace(",", "")) * 12, 2)
    elif amounts:
        exposure = amounts[0]
    if days_left is not None and days_left < 0 and auto:
        next_action = "Already renewed into the trap: send the letter now to stop the NEXT term, and ask for a goodwill exit in writing."
    elif days_left is not None and days_left <= 14:
        next_action = "Send the letter this week — the cancel-by window closes in days, not months."
    elif auto:
        next_action = "Calendar the cancel-by date today, then send the letter before it. Silence is consent here."
    elif score >= 20:
        next_action = "No auto-renew trap, but diarise the term end so it does not lapse by accident."
    else:
        next_action = "Friendly terms. Keep the report in Box and re-check if the provider changes them."
    letter = make_letter(name, party, renewal, cancel_by, notice_days)
    report_md = make_report(name, party, renewal, cancel_by, notice_days, auto,
                            amounts, score, verdict, reasons, findings)
    return {
        "name": name, "party": party, "renewal": str(renewal) if renewal else None,
        "notice_days": notice_days, "cancel_by": str(cancel_by) if cancel_by else None,
        "days_left": days_left, "auto_renew": auto, "amounts": amounts[:5],
        "score": score, "verdict": verdict, "reasons": reasons, "findings": findings,
        "dates_found": [str(d["date"]) for d in dates], "letter": letter, "report_md": report_md,
        "exposure": exposure, "next_action": next_action,
        "today": str(today),
    }

def make_letter(name, party, renewal, cancel_by, notice_days):
    who = party or "the provider"
    return (
        f"Subject: Notice of non-renewal / cancellation — {name}\n\n"
        f"Hello {who} team,\n\n"
        f"Please treat this message as formal notice that I do not wish to renew "
        f"my agreement ({name})"
        + (f", which is due to renew on {renewal}" if renewal else "")
        + ". Please cancel / do not renew it at the end of the current term"
        + (f", in line with the {notice_days}-day notice period" if notice_days else "")
        + (f" (notice given before the {cancel_by} deadline)" if cancel_by else "")
        + ".\n\nPlease confirm in writing that the agreement will end without "
          "further charges, and let me know if any final balance applies.\n\n"
          "Thank you,\n[Your name]\n[Account / customer ID]\n"
          "— drafted by ClauseClaus on a Fly.io Sprite; review before sending.")

def make_report(name, party, renewal, cancel_by, notice_days, auto, amounts,
                score, verdict, reasons, findings):
    lines = [f"# ClauseClaus report — {name}", "",
             f"- Provider: {party or 'not detected'}",
             f"- Renewal / term end: {renewal or 'not detected'}",
             f"- Auto-renews: {'YES' if auto else 'not detected'}",
             f"- Notice period: {f'{notice_days} days' if notice_days else 'not detected'}",
             f"- **Cancel by: {cancel_by or 'unknown'}**",
             f"- Amounts mentioned: {', '.join(str(a) for a in amounts[:5]) or 'none'}",
             f"- Risk score: **{score}/100 — {verdict}**", "", "## Why", ""]
    lines += [f"- {r}" for r in reasons] or ["- No trap clauses detected."]
    lines += ["", "## Evidence (quoted clauses)", ""]
    lines += [f"- **{f['title']}**: “{f['evidence']}”" for f in findings] or ["- None."]
    lines += ["", "_Generated by ClauseClaus on a Fly.io Sprite. Box token never entered the Sprite. Not legal advice._"]
    return "\n".join(lines)

SAMPLES = {
 "gym": ("FitLife Gym membership", """MEMBERSHIP AGREEMENT between FitLife Gym Ltd and the member.
The Initial Term is 12 months starting January 15, 2026 and the membership renews on January 15, 2027.
This agreement will automatically renew for successive one-year terms unless cancelled.
Cancellation requires at least 90 days prior written notice before the renewal date.
The monthly fee is $49 per month. We may increase the monthly fee at each renewal.
An early termination fee of $199 applies if you cancel during the Initial Term. Fees are non-refundable."""),
 "saas": ("CloudDesk SaaS subscription", """SUBSCRIPTION TERMS with CloudDesk Inc.
Your plan renews on March 1, 2027 and will auto-renew for successive annual terms.
To cancel, give notice of termination at least 30 days before renewal.
The annual fee is $1,188 per year, billed annually. CloudDesk may adjust the price at renewal with 30 days notice."""),
 "hosting": ("HostNine hosting plan", """HOSTING AGREEMENT with HostNine.
This plan expires on February 10, 2027. It does not auto-renew; service simply stops unless you buy again.
The price is $72 per year. You may cancel at any time from the dashboard with no cancellation fee."""),
 "insurance": ("NorthShield home insurance", """POLICY SCHEDULE with NorthShield Insurance.
Cover renews on April 20, 2027 and will automatically renew for successive one-year terms unless you tell us otherwise.
To stop renewal, written notice of non-renewal must reach us at least 45 days before the renewal date.
The annual premium is $864 per year. We may increase the premium at renewal based on claims history.
A cancellation fee of $75 applies mid-term. The minimum term is 12 months and premiums are non-refundable."""),
}

# ---------------------------------------------------------------- Box client
class BoxError(Exception): pass

def _http(method, url, data=None, headers=None, opener=None):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

class BoxClient:
    """Talks to Box ONLY through the Sprites connector gateway.
    No Authorization header, no token in this process — the gateway
    attaches the stored credential outside the Sprite."""
    def __init__(self, gateway=BOX_GATEWAY_URL, opener=None):
        self.gw, self.opener = gateway.rstrip("/"), opener
    @property
    def configured(self): return bool(self.gw)
    def _call(self, method, path, data=None, headers=None):
        if not self.configured: raise BoxError("BOX_GATEWAY_URL not set — connect the Box connector first")
        status, body = _http(method, self.gw + path, data, headers, self.opener)
        if status >= 400: raise BoxError(f"Box gateway {status}: {body[:200]!r}")
        return body
    def list_folder(self, folder_id="0"):
        body = self._call("GET", f"/2.0/folders/{folder_id}/items?fields=id,name,type,size,modified_at&limit=100")
        return json.loads(body).get("entries", [])
    def download_text(self, file_id):
        return self._call("GET", f"/2.0/files/{file_id}/content").decode("utf-8", "replace")
    def upload(self, name, content, folder_id="0"):
        # gateway upload path is upload/files/content, attributes BEFORE file
        boundary = "----clauseclaus" + uuid.uuid4().hex
        attrs = json.dumps({"name": name, "parent": {"id": str(folder_id)}})
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"attributes\"\r\n\r\n{attrs}\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
                f"Content-Type: text/plain\r\n\r\n").encode() + content.encode() + f"\r\n--{boundary}--\r\n".encode()
        out = self._call("POST", "/upload/files/content", body,
                         {"Content-Type": f"multipart/form-data; boundary={boundary}"})
        entries = json.loads(out).get("entries", [])
        return entries[0] if entries else json.loads(out)

BOX = BoxClient()
AUDIT = []
def audit(event, detail=""):
    AUDIT.append({"at": datetime.now().isoformat(timespec="seconds"), "event": event, "detail": detail})
    del AUDIT[:-50]

# ---------------------------------------------------------------- web UI
PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ClauseClaus · Renewal Radar — It renews itself. We read it first.</title>
<meta name="description" content="An agent on a Fly.io Sprite reads your Box contracts, finds the auto-renew trap, computes the cancel-by date, and files the escape letter back to Box.">
<style>
:root{--cob:#0b2fd6;--deep:#04135c;--navy:#071a4d;--coral:#ff5a3c;--coral2:#ff8a70;--sky:#7fd4ff;--paper:#ffffff;--mist:#eaf0ff;--ink:#0a1638;--mut:#5b6b96;--line:#c9d6ff;--ok:#0a9d6e;--amber:#e07b00}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;color:var(--ink);font-family:"Avenir Next","Segoe UI",Inter,system-ui,sans-serif;overflow-x:hidden;
 background:linear-gradient(180deg,#dbe7ff 0,#f4f7ff 340px,#ffffff 100%)}
::selection{background:var(--coral);color:#fff}
.grain{display:none}#snow{display:none}
.topbar{position:relative;z-index:5;display:flex;justify-content:space-between;align-items:center;gap:12px;
 padding:14px clamp(16px,4vw,44px);background:var(--deep);color:#cfe0ff;
 font-family:ui-monospace,Menlo,monospace;font-size:11px;letter-spacing:.18em;text-transform:uppercase}
.seal{display:inline-grid;place-items:center;width:38px;height:38px;border-radius:50%;flex:none;
 background:radial-gradient(circle,#fff 0 18%,transparent 19%),conic-gradient(from 0deg,var(--coral) 0 18%,#ffffff33 18% 100%),var(--cob);
 color:#fff;font-weight:900;font-size:12px;box-shadow:0 0 0 2px #ffffff55,0 6px 16px #0006}
.brand{display:flex;align-items:center;gap:12px;color:#fff;font-size:13px;font-weight:700}
/* sticky sheet menu */
.menu{position:sticky;top:0;z-index:30;display:flex;gap:6px;align-items:center;
 padding:10px clamp(12px,3vw,36px);background:#fffffff2;backdrop-filter:blur(14px);border-bottom:2px solid var(--cob)}
.menu .seal{width:32px;height:32px;font-size:11px}
.menu nav{display:flex;gap:6px;margin-left:10px;flex:1;overflow-x:auto;scrollbar-width:none}
.menu nav::-webkit-scrollbar{display:none}
.mbtn{flex:1;min-width:104px;font-family:ui-monospace,monospace;font-size:12px;font-weight:700;letter-spacing:.1em;text-transform:uppercase;
 background:var(--mist);color:var(--navy);border:1px solid var(--line);border-radius:12px;padding:12px 10px;cursor:pointer;transition:.22s;white-space:nowrap}
.mbtn small{display:block;font-size:9px;letter-spacing:.2em;color:var(--mut);margin-top:3px}
.mbtn:hover{border-color:var(--cob);transform:translateY(-1px)}
.mbtn.active{background:var(--cob);border-color:var(--cob);color:#fff;box-shadow:0 10px 24px #0b2fd644}
.mbtn.active small{color:var(--sky)}
.menu .badge{font-family:ui-monospace,monospace;font-size:10px;letter-spacing:.14em;color:var(--coral);font-weight:700;text-transform:uppercase;white-space:nowrap}
.sheet{display:none}.sheet.active{display:block;animation:sheetin .45s cubic-bezier(.2,.9,.25,1)}
@keyframes sheetin{from{opacity:0;transform:translateY(16px)}to{opacity:1;transform:none}}
.sheet .reveal{opacity:1;transform:none}
.pager{max-width:1320px;margin:auto;padding:0 clamp(16px,4vw,44px) 34px;display:flex;justify-content:space-between;gap:10px}
/* hero + radar */
.hero{position:relative;display:grid;grid-template-columns:minmax(0,1.02fr) minmax(0,.98fr);gap:clamp(20px,4vw,56px);
 padding:clamp(22px,4vw,48px) clamp(16px,4vw,44px) 26px;max-width:1320px;margin:auto;align-items:start}
.hero>*{min-width:0}
.kicker{font-family:ui-monospace,monospace;letter-spacing:.3em;font-size:11px;font-weight:700;text-transform:uppercase;color:var(--coral)}
h1{font-size:clamp(46px,7.2vw,96px);line-height:.92;margin:.14em 0 .2em;font-weight:900;letter-spacing:-.03em;color:var(--deep)}
h1 .thin{display:block;font-weight:300;color:var(--cob);letter-spacing:-.02em}
h1 .red{color:var(--coral)}
.lede{font-size:clamp(16px,2vw,20px);line-height:1.6;color:#2b3a6e;max-width:560px}
.lede b{color:var(--deep)}.lede .u{border-bottom:4px solid var(--coral);padding-bottom:1px;font-weight:800}
.meta{display:flex;flex-wrap:wrap;gap:8px;margin-top:20px;font-family:ui-monospace,monospace;font-size:11px}
.meta span{border:1px solid var(--line);border-radius:999px;padding:7px 12px;color:var(--navy);background:#fff}
.meta b{color:var(--cob)}
.radar-row{display:flex;gap:18px;align-items:center;margin-top:26px}
.radar{position:relative;width:148px;height:148px;flex:none;border-radius:50%;overflow:hidden;
 background:radial-gradient(circle,#0a2a9e 0 34%,#071f78 35% 62%,#04135c 63%);
 box-shadow:0 18px 40px #04135c55,inset 0 0 0 3px #7fd4ff88}
.radar:before{content:"";position:absolute;inset:0;border-radius:50%;
 background:repeating-radial-gradient(circle,transparent 0 22px,#7fd4ff55 22px 23px),
 linear-gradient(90deg,transparent 49.6%,#7fd4ff66 49.6% 50.4%,transparent 50.4%),
 linear-gradient(0deg,transparent 49.6%,#7fd4ff66 49.6% 50.4%,transparent 50.4%)}
.radar .sweep{position:absolute;inset:0;border-radius:50%;
 background:conic-gradient(from 0deg,#7fd4ffcc 0deg,transparent 70deg);animation:sweep 3.6s linear infinite}
@keyframes sweep{to{transform:rotate(360deg)}}
.radar .blip{position:absolute;width:11px;height:11px;border-radius:50%;background:var(--coral);
 box-shadow:0 0 0 4px #ff5a3c44,0 0 14px var(--coral);animation:blip 1.8s ease-in-out infinite}
.radar .blip.b1{left:66%;top:26%}.radar .blip.b2{left:30%;top:64%;animation-delay:.6s;background:var(--sky);box-shadow:0 0 0 4px #7fd4ff44,0 0 14px var(--sky)}
.radar .blip.b3{left:52%;top:78%;animation-delay:1.1s}
@keyframes blip{0%,100%{transform:scale(.75);opacity:.65}50%{transform:scale(1.25);opacity:1}}
.radar-copy{font-family:ui-monospace,monospace;font-size:12px;line-height:1.9;color:var(--navy);letter-spacing:.04em}
.radar-copy b{color:var(--coral);text-transform:uppercase;letter-spacing:.16em;font-size:11px}
/* dossier = radar contact card */
.dossier-wrap{position:relative}
.tabs{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 14px}
.tab{font-family:ui-monospace,monospace;font-size:12px;font-weight:700;background:#fff;color:var(--navy);
 border:1px solid var(--line);border-radius:999px;padding:10px 16px;cursor:pointer;transition:.25s}
.tab:hover{border-color:var(--cob)}
.tab.active{background:var(--coral);border-color:var(--coral);color:#fff;box-shadow:0 8px 22px #ff5a3c55}
.dossier{position:relative;background:#fff;color:var(--ink);border:2px solid var(--cob);border-radius:20px;
 padding:26px;box-shadow:0 30px 60px #04135c33;transition:transform .5s cubic-bezier(.2,.9,.25,1)}
.dossier:hover{transform:translateY(-4px)}
.dossier:before{content:"";position:absolute;left:0;right:0;top:0;height:10px;border-radius:20px 20px 0 0;
 background:repeating-linear-gradient(90deg,var(--cob) 0 26px,var(--sky) 26px 52px,var(--coral) 52px 78px,#fff 78px 104px)}
.dossier .file-no{font-family:ui-monospace,monospace;font-size:10px;font-weight:700;letter-spacing:.24em;color:var(--cob);
 text-transform:uppercase;display:flex;justify-content:space-between;gap:10px;margin-top:6px}
.dossier h2{margin:.35em 0 .1em;font-size:clamp(24px,3vw,34px);line-height:1.05;color:var(--deep);letter-spacing:-.02em}
.dossier .party{color:var(--mut);margin-bottom:14px;font-family:ui-monospace,monospace;font-size:12px}
.clause{font-size:14.5px;line-height:1.7;color:#24315e;max-height:300px;overflow:auto;padding-right:6px;white-space:pre-wrap}
.clause mark{background:linear-gradient(transparent 55%,#ffd166aa 55%);color:inherit;padding:0 2px;border-radius:2px;transition:background .3s}
.clause mark.hot{background:var(--coral);color:#fff}
.stamp{position:absolute;right:18px;top:70px;transform:rotate(-10deg) scale(2.2);opacity:0;
 border:4px solid var(--coral);color:var(--coral);font-family:ui-monospace,monospace;font-weight:900;
 letter-spacing:.14em;font-size:clamp(20px,3vw,30px);padding:6px 16px;border-radius:8px;text-transform:uppercase;
 pointer-events:none;background:#ffffffcc}
.stamp.on{animation:slam .45s cubic-bezier(.2,1.6,.4,1) forwards}
@keyframes slam{to{transform:rotate(-10deg) scale(1);opacity:.95}}
.string{display:none}
/* departure ticker */
.ticker{margin:0;background:var(--deep);color:var(--sky);overflow:hidden;white-space:nowrap;
 font-family:ui-monospace,monospace;font-size:12px;font-weight:700;letter-spacing:.22em;text-transform:uppercase;padding:12px 0}
.ticker div{display:inline-block;animation:tick 30s linear infinite}
@keyframes tick{to{transform:translateX(-50%)}}
/* verdict departure board */
.stage{max-width:1320px;margin:auto;padding:clamp(22px,4vw,44px) clamp(16px,4vw,44px)}
.stage-head{display:grid;grid-template-columns:auto 1fr auto;gap:clamp(16px,4vw,48px);align-items:center;
 background:linear-gradient(135deg,var(--deep),var(--cob));border-radius:24px;padding:clamp(20px,3.5vw,38px);
 color:#fff;box-shadow:0 30px 60px #04135c44}
.dial{position:relative;width:clamp(150px,20vw,210px);aspect-ratio:1}
.dial svg{width:100%;height:100%;transform:rotate(-90deg)}
.dial .num{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center}
.dial .num b{font-size:clamp(44px,6vw,64px);line-height:1}
.dial .num small{font-family:ui-monospace,monospace;letter-spacing:.2em;font-size:10px;color:var(--sky);text-transform:uppercase}
.verdict{font-size:clamp(42px,7vw,88px);font-weight:900;line-height:.92;text-transform:uppercase;letter-spacing:-.02em}
.verdict small{letter-spacing:0;font-family:inherit;display:block;font-size:clamp(14px,1.6vw,17px);font-weight:400;text-transform:none;color:#d7e4ff;margin-top:10px;line-height:1.55;max-width:520px}
.countdown{text-align:right;background:#ffffff14;border:1px solid #ffffff33;border-radius:18px;padding:18px 22px}
.countdown .big{font-size:clamp(40px,6vw,72px);font-weight:900;color:#fff;line-height:1;font-family:ui-monospace,monospace}
.countdown .lbl{font-family:ui-monospace,monospace;font-size:10px;letter-spacing:.24em;text-transform:uppercase;color:var(--sky);margin-top:6px}
.timeline{margin:38px 0 6px;position:relative}
.tl-track{position:relative;height:8px;border-radius:99px;background:linear-gradient(90deg,var(--sky),var(--cob),var(--coral))}
.tl-dot{position:absolute;top:50%;width:20px;height:20px;border-radius:50%;background:#fff;border:5px solid var(--cob);transform:translate(-50%,-50%)}
.tl-dot.red{border-color:var(--coral)}
.tl-labels{display:flex;justify-content:space-between;gap:10px;margin-top:16px;font-family:ui-monospace,monospace;font-size:11px;letter-spacing:.1em;text-transform:uppercase;color:var(--mut)}
.tl-labels b{display:block;color:var(--deep);font-size:15px;margin-top:3px}
.tl-labels .mid{text-align:center}.tl-labels .end{text-align:right}
.tl-labels .mid b{color:var(--cob)}.tl-labels .end b{color:var(--coral)}
.notes{margin-top:36px;border-top:2px solid var(--line)}
.note{display:grid;grid-template-columns:170px 1fr auto;gap:18px;align-items:baseline;padding:17px 8px;border-bottom:1px solid var(--line);cursor:pointer;transition:.25s;border-radius:8px}
.note:hover,.note.active{background:var(--mist);padding-left:16px}
.note .kind{font-family:ui-monospace,monospace;font-size:10px;font-weight:700;letter-spacing:.22em;text-transform:uppercase}
.note .kind.danger{color:var(--coral)}.note .kind.warn{color:var(--amber)}.note .kind.info{color:var(--ok)}
.note h3{margin:0 0 4px;font-size:20px;color:var(--deep)}
.note p{margin:0;color:#43538a;line-height:1.55}
.note .pts{font-family:ui-monospace,monospace;color:var(--cob);font-weight:700;font-size:13px;white-space:nowrap}
.action{margin-top:26px;border-left:5px solid var(--coral);background:#fff1ec;border-radius:0 16px 16px 0;
 padding:18px 22px;font-size:clamp(17px,2.2vw,23px);line-height:1.5;color:var(--deep);font-weight:600}
.action b{color:var(--coral);font-family:ui-monospace,monospace;font-size:11px;letter-spacing:.24em;text-transform:uppercase;display:block;margin-bottom:6px}
.compare{display:grid;grid-template-columns:repeat(4,1fr);border:2px solid var(--line);border-radius:18px;overflow:hidden;margin-top:32px;background:#fff}
.cmp{padding:18px;border:0;border-right:1px solid var(--line);cursor:pointer;background:#fff;transition:.25s;text-align:left;color:var(--ink);font-family:inherit}
.cmp:last-child{border-right:0}.cmp:hover{background:var(--mist)}
.cmp.active{background:#ffe9e3;box-shadow:inset 0 4px 0 var(--coral)}
.cmp .ex{font-family:ui-monospace,monospace;font-size:10px;font-weight:700;letter-spacing:.2em;text-transform:uppercase;color:var(--mut)}
.cmp .vd{font-size:clamp(20px,2.4vw,30px);font-weight:900;margin:6px 0 2px}
.cmp .sc{font-family:ui-monospace,monospace;font-size:12px;color:var(--cob);font-weight:700}
.cmp .cb{font-family:ui-monospace,monospace;font-size:11px;color:var(--mut);margin-top:6px;line-height:1.6}
.whatif{margin-top:30px;border:2px dashed var(--sky);border-radius:18px;padding:20px 22px;background:#eef6ff}
.whatif h3{margin:0 0 4px;font-size:22px;color:var(--deep)}.whatif p{margin:0 0 14px;color:#43538a}
.whatif label{font-family:ui-monospace,monospace;font-size:11px;font-weight:700;letter-spacing:.16em;text-transform:uppercase;color:var(--mut);display:block;margin:12px 0 6px}
input[type=range]{width:100%;accent-color:var(--coral);height:28px}
.wi-out{font-family:ui-monospace,monospace;font-size:14px;color:var(--cob);font-weight:700;margin-top:10px;line-height:1.7}
/* letter = exit ticket */
.letter-sec{max-width:1320px;margin:auto;padding:clamp(22px,4vw,44px) clamp(16px,4vw,44px);
 display:grid;grid-template-columns:minmax(0,.85fr) minmax(0,1.15fr);gap:clamp(20px,4vw,56px);align-items:start}
.letter-copy h2{font-size:clamp(34px,5vw,58px);line-height:.98;margin:.1em 0 .3em;color:var(--deep);letter-spacing:-.02em}
.letter-copy p{color:#43538a;line-height:1.65;font-size:17px}
.btn{font-family:ui-monospace,monospace;font-weight:700;letter-spacing:.05em;border:0;border-radius:999px;padding:15px 26px;cursor:pointer;font-size:13px;transition:.25s}
.btn.red{background:var(--coral);color:#fff;box-shadow:0 12px 28px #ff5a3c44}.btn.red:hover{transform:translateY(-2px)}
.btn.ghost{background:#fff;color:var(--navy);border:1px solid var(--line)}.btn.ghost:hover{border-color:var(--cob)}
.row{display:flex;gap:10px;flex-wrap:wrap;margin-top:18px}
.paper{position:relative;background:#fff;color:var(--ink);border:2px solid var(--cob);border-radius:20px;
 padding:38px clamp(20px,3.5vw,44px) 34px;box-shadow:0 30px 60px #04135c33;overflow:hidden}
.paper:before{content:"EXIT TICKET · NON-RENEWAL";position:absolute;left:0;right:0;top:0;padding:8px 18px;
 background:var(--cob);color:#fff;font-family:ui-monospace,monospace;font-size:10px;font-weight:700;letter-spacing:.28em}
.paper:after{content:"";position:absolute;right:96px;top:0;bottom:0;border-left:2px dashed var(--line)}
.paper pre{white-space:pre-wrap;font:14.5px/1.75 ui-monospace,Menlo,monospace;margin:14px 70px 0 0;color:#24315e}
.wax{position:absolute;right:20px;bottom:22px;width:58px;height:58px;border-radius:50%;
 background:radial-gradient(circle,#fff 0 18%,transparent 19%),conic-gradient(from 0deg,var(--coral) 0 18%,#ffffff33 18% 100%),var(--cob);
 display:grid;place-items:center;color:#fff;font-weight:900;font-size:13px;box-shadow:0 8px 18px #04135c44}
.personal{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:16px}
.personal input{background:#fff;color:var(--ink);border:1px solid var(--line);border-radius:10px;padding:12px;font:13px ui-monospace,monospace;width:100%}
.tone{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}
/* box route */
.feed{border-top:2px solid var(--line);background:linear-gradient(180deg,#eaf0ff,transparent)}
.feed-in{max-width:1320px;margin:auto;padding:clamp(26px,4vw,48px) clamp(16px,4vw,44px);display:grid;grid-template-columns:1fr 1fr;gap:clamp(20px,4vw,56px)}
.feed h2{font-size:clamp(28px,4vw,44px);margin:.1em 0 .35em;line-height:1;color:var(--deep);letter-spacing:-.02em}
.feed p{color:#43538a;line-height:1.65}
textarea,input[type=text]{width:100%;background:#fff;color:var(--ink);border:1px solid var(--line);border-radius:12px;padding:14px;font:13.5px/1.6 ui-monospace,monospace}
textarea{min-height:160px;resize:vertical}textarea:focus,input:focus{outline:2px solid var(--cob);border-color:transparent}
.route{display:flex;align-items:center;margin:26px 0;font-family:ui-monospace,monospace;font-size:11px;font-weight:700;letter-spacing:.14em;text-transform:uppercase}
.route .node{border:2px solid var(--cob);color:#fff;border-radius:999px;padding:10px 16px;background:var(--cob);white-space:nowrap}
.route .node:last-child{background:var(--coral);border-color:var(--coral)}
.route .wire{flex:1;height:3px;background:repeating-linear-gradient(90deg,var(--cob) 0 8px,transparent 8px 16px);min-width:22px;animation:wire 1.2s linear infinite}
@keyframes wire{to{background-position:16px 0}}
.small{font-family:ui-monospace,monospace;font-size:12px;color:var(--mut);line-height:1.7}
.faq{max-width:1320px;margin:auto;padding:10px clamp(16px,4vw,44px) 44px}
.faq details{border-bottom:1px solid var(--line);padding:16px 4px}
.faq summary{cursor:pointer;font-size:19px;font-weight:800;color:var(--deep)}
.faq p{color:#43538a;line-height:1.65;max-width:820px}
.audit{font-family:ui-monospace,monospace;font-size:12px;color:var(--mut);line-height:1.9;margin-top:14px;max-height:180px;overflow:auto}
.audit b{color:var(--cob)}
footer{border-top:2px solid var(--line);padding:24px clamp(16px,4vw,44px) 38px;display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;
 font-family:ui-monospace,monospace;font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:var(--mut)}
.reveal{opacity:1;transform:none}
@media(max-width:900px){
 .hero{grid-template-columns:1fr;padding-top:22px;gap:20px}
 .stage-head{grid-template-columns:1fr}
 .countdown{text-align:left}.dial{width:160px}
 .note{grid-template-columns:1fr;gap:4px}
 .letter-sec,.feed-in{grid-template-columns:1fr}
 .topbar .right{display:none}
 .tabs{flex-wrap:nowrap;overflow-x:auto;padding-bottom:4px}.tab{white-space:nowrap;padding:9px 13px;font-size:11px}
 .clause{max-height:240px}
 .menu{padding:8px 10px calc(8px + env(safe-area-inset-bottom))}
 .menu .badge,.menu .seal{display:none}
 .menu nav{margin-left:0}
 .mbtn{min-width:0;padding:10px 4px;font-size:11px;border-radius:10px}
 .mbtn small{font-size:8px}
 .compare{grid-template-columns:1fr 1fr}.cmp{border-bottom:1px solid var(--line)}
 .personal{grid-template-columns:1fr}
 .radar{width:118px;height:118px}
 .paper:after{display:none}.paper pre{margin-right:0}
}
@media print{body{background:#fff}.topbar,.ticker,.feed,.faq,footer,.tabs,.row,.menu,.pager{display:none!important}
 .sheet{display:block!important}.dossier,.paper{box-shadow:none}.stage,.hero,.letter-sec{padding:12px}}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}


/* How-to tutorial: guide sheet + first-visit Santa coach */
.guide{max-width:980px;margin:0 auto;padding:28px 20px 40px}
.guide h2{font-size:clamp(30px,5vw,52px);line-height:1.02;margin:6px 0 10px}
.guide-steps{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:20px 0}
.gstep{background:#fff;border:1px solid var(--line);border-radius:18px;padding:16px;cursor:pointer;text-align:left;color:var(--ink)}
.gstep b{display:block;font-size:17px;margin:8px 0 6px}.gstep p{color:var(--mut);line-height:1.55;font-size:14px;margin:0}
.gnum{display:inline-grid;place-items:center;width:34px;height:34px;border-radius:50%;background:var(--cob);color:#fff;font-weight:800}
.gstep:nth-child(2) .gnum{background:var(--coral)}.gstep:nth-child(3) .gnum{background:#e07b00}.gstep:nth-child(4) .gnum{background:#0a9d6e}
.coach{position:fixed;inset:0;z-index:80;background:#04135ccc;display:none;place-items:end center;padding:14px}
.coach.open{display:grid}
.coach-card{width:min(560px,100%);background:#fff;border-radius:24px;padding:20px;box-shadow:0 24px 70px #0008;position:relative}
.coach-top{display:flex;gap:14px;align-items:center}
.santa-mini{width:74px;height:74px;flex:none;border-radius:50%;background:radial-gradient(circle at 50% 38%,#f6c79b 0 28%,#fff 29% 48%,#d92b1f 49%);position:relative;animation:santabob 3s ease-in-out infinite}
.santa-mini:before{content:"";position:absolute;left:14px;right:14px;top:2px;height:22px;background:#d92b1f;border-radius:20px 20px 6px 6px;border-bottom:7px solid #fff}
.santa-mini:after{content:"● ●";position:absolute;inset:30px 0 auto;text-align:center;font-size:10px;letter-spacing:8px;color:#241a12}
.coach h2{margin:0;font-size:26px;line-height:1.1}.coach p{color:var(--mut);line-height:1.6}
.coach-dots{display:flex;gap:6px;margin:14px 0}.coach-dots i{height:6px;flex:1;border-radius:99px;background:var(--mist)}.coach-dots i.on{background:var(--coral)}
.coach-actions{display:flex;gap:8px;flex-wrap:wrap}.coach-actions .btn{flex:1;justify-content:center}
@media(max-width:700px){.guide-steps{grid-template-columns:1fr 1fr}.guide{padding:20px 14px 30px}.coach-card{padding:16px}.santa-mini{width:60px;height:60px}}
@media(max-width:420px){.guide-steps{grid-template-columns:1fr}.mbtn{font-size:10px;padding:9px 2px}}

/* Santa Claus — original illustrated SVG, animated */
.sleigh{position:absolute;top:6px;left:-180px;width:150px;z-index:0;opacity:.9;pointer-events:none;
 animation:sleighfly 26s linear infinite}
@keyframes sleighfly{0%{transform:translate(0,0) rotate(-2deg)}25%{transform:translate(32vw,-14px) rotate(2deg)}
 50%{transform:translate(58vw,4px) rotate(-2deg)}75%{transform:translate(84vw,-12px) rotate(2deg)}
 100%{transform:translate(112vw,0) rotate(-2deg)}}
.hero{overflow:hidden}
.santa{width:168px;flex:none;filter:drop-shadow(0 16px 24px #04135c44);animation:santabob 3.2s ease-in-out infinite}
@keyframes santabob{0%,100%{transform:translateY(0) rotate(-1deg)}50%{transform:translateY(-8px) rotate(1deg)}}
.santa .arm-wave{transform-origin:128px 96px;animation:wave 2.4s ease-in-out infinite}
@keyframes wave{0%,100%{transform:rotate(0deg)}50%{transform:rotate(-16deg)}}
.santa .dish{transform-origin:34px 74px;animation:dishscan 4s ease-in-out infinite}
@keyframes dishscan{0%,100%{transform:rotate(-8deg)}50%{transform:rotate(10deg)}}
.santa .twinkle{animation:twinkle 1.6s ease-in-out infinite}
.santa .twinkle.t2{animation-delay:.5s}.santa .twinkle.t3{animation-delay:1s}
@keyframes twinkle{0%,100%{opacity:.25}50%{opacity:1}}
@media(max-width:900px){.santa{width:118px}.sleigh{width:104px;animation-duration:20s}.radar-row{flex-wrap:wrap}}
</style></head><body>
<div class="grain"></div><canvas id="snow"></canvas>
<div class="topbar"><div class="brand"><span class="seal">CC</span> ClauseClaus · Renewal Radar</div>
<div class="right">Fly.io Hack-mas · Best Box · <span id="boxbadge">Box: checking…</span></div></div>

<div class="menu"><span class="seal">CC</span><nav id="sheetmenu" aria-label="ClauseClaus sheets">
<button class="mbtn active" data-sheet="dossier">Dossier<small>exhibit</small></button>
<button class="mbtn" data-sheet="verdict">Verdict<small>charges</small></button>
<button class="mbtn" data-sheet="letter">Letter<small>escape</small></button>
<button class="mbtn" data-sheet="box">Box<small>loop · feed</small></button>
<button class="mbtn" data-sheet="guide">Guide<small>how to use</small></button>
</nav><span class="badge" id="menubadge">Radar · live sweep</span></div>
<main>
<section class="sheet active" id="sheet-dossier">
<header class="hero">
<svg class="sleigh" viewBox="0 0 220 84" aria-hidden="true">
 <path d="M8 66 Q90 78 196 58" fill="none" stroke="#0b2fd6" stroke-width="4" stroke-linecap="round" opacity=".45"/>
 <!-- reindeer -->
 <g fill="#04135c">
  <ellipse cx="178" cy="40" rx="24" ry="11"/>
  <path d="M196 34 L212 22 L218 30 L204 42Z"/>
  <path d="M162 48 l-8 14 M176 50 l-2 15 M190 48 l6 13" stroke="#04135c" stroke-width="5" stroke-linecap="round" fill="none"/>
  <path d="M210 22 q4-12 14-14 M212 24 q10-8 18-6" stroke="#04135c" stroke-width="3.5" fill="none" stroke-linecap="round"/>
 </g>
 <circle cx="219" cy="29" r="4" fill="#ff5a3c"/>
 <!-- reins -->
 <path d="M104 34 Q150 26 196 32" fill="none" stroke="#ff5a3c" stroke-width="2.5"/>
 <!-- sleigh -->
 <path d="M28 58 Q30 34 58 32 L104 32 Q112 48 96 58 Q60 66 28 58Z" fill="#d92b1f"/>
 <path d="M22 66 Q70 76 118 62" fill="none" stroke="#ffb020" stroke-width="4" stroke-linecap="round"/>
 <!-- Santa silhouette in sleigh -->
 <circle cx="66" cy="22" r="11" fill="#f6c79b"/>
 <path d="M54 18 Q60 4 76 6 Q86 8 88 16 L56 20Z" fill="#d92b1f"/><circle cx="89" cy="18" r="4.5" fill="#fff"/>
 <path d="M56 28 Q66 42 78 28 L76 40 L58 40Z" fill="#fff"/>
 <rect x="84" y="24" width="20" height="16" rx="3" fill="#0b2fd6"/>
 <path d="M94 24 v16 M84 32 h20" stroke="#7fd4ff" stroke-width="2.5"/>
</svg>
 <div>
  <div class="kicker">Renewal Radar · Auto-renewal sweep</div>
  <h1>It renews<br><span class="red">itself.</span><span class="thin">We read it first.</span></h1>
  <p class="lede">Your agent lives on a <b>Fly.io Sprite</b>, opens the contracts sleeping in your <b>Box</b> — gym, SaaS, hosting, insurance — drags the trap clause into the light, computes the exact <span class="u">cancel-by date</span>, and files the escape letter back into Box.</p>
  <div class="meta"><span>Sprite <b>persistent agent</b></span><span>Box token <b>never on the Sprite</b></span><span>Verdict <b>in seconds</b></span></div>
  <div class="radar-row"><div class="radar" aria-hidden="true"><div class="sweep"></div><span class="blip b1"></span><span class="blip b2"></span><span class="blip b3"></span></div>
  
<svg class="santa" viewBox="0 0 180 190" role="img" aria-label="Santa Claus, Renewal Radar operator">
 <!-- radar dish in left hand -->
 <g class="dish">
  <path d="M6 52 Q34 30 52 58 Q30 66 6 52Z" fill="#0b2fd6"/>
  <path d="M10 52 Q32 38 46 56" fill="none" stroke="#7fd4ff" stroke-width="3" stroke-linecap="round"/>
  <line x1="30" y1="52" x2="46" y2="42" stroke="#ff5a3c" stroke-width="3" stroke-linecap="round"/>
  <circle cx="48" cy="41" r="4.5" fill="#ff5a3c"/>
  <path d="M18 40 q-8-8-3-16 M30 34 q-6-10 1-18" fill="none" stroke="#7fd4ff" stroke-width="2.5" stroke-linecap="round" class="twinkle"/>
 </g>
 <!-- body / suit -->
 <path d="M52 182 Q48 118 78 104 L112 104 Q140 118 136 182 Z" fill="#d92b1f"/>
 <path d="M88 104 L100 104 L98 182 L90 182 Z" fill="#fff"/>
 <rect x="52" y="150" width="84" height="15" rx="4" fill="#241a12"/>
 <rect x="86" y="150" width="17" height="15" rx="3" fill="none" stroke="#ffb020" stroke-width="4"/>
 <circle cx="94" cy="122" r="4" fill="#ffb020"/><circle cx="94" cy="136" r="4" fill="#ffb020"/>
 <!-- left arm to dish -->
 <path d="M62 116 Q40 104 34 82" fill="none" stroke="#d92b1f" stroke-width="17" stroke-linecap="round"/>
 <circle cx="34" cy="79" r="9" fill="#f6c79b"/>
 <!-- waving right arm -->
 <g class="arm-wave">
  <path d="M126 116 Q150 104 156 78" fill="none" stroke="#d92b1f" stroke-width="17" stroke-linecap="round"/>
  <circle cx="157" cy="72" r="10" fill="#f6c79b"/>
  <path d="M157 62 v-9 M148 65 l-6-7 M166 65 l6-7" stroke="#f6c79b" stroke-width="4" stroke-linecap="round"/>
 </g>
 <!-- beard -->
 <path d="M58 62 Q54 116 94 128 Q134 116 130 62 Q118 92 94 92 Q70 92 58 62Z" fill="#ffffff"/>
 <path d="M72 100 q6 14 14 18 M104 100 q-4 14-12 18" fill="none" stroke="#dbe7ff" stroke-width="3" stroke-linecap="round"/>
 <!-- face -->
 <circle cx="94" cy="62" r="31" fill="#f6c79b"/>
 <circle cx="72" cy="72" r="7" fill="#ff9d8a" opacity=".8"/><circle cx="116" cy="72" r="7" fill="#ff9d8a" opacity=".8"/>
 <circle cx="83" cy="58" r="3.6" fill="#241a12"/><circle cx="105" cy="58" r="3.6" fill="#241a12"/>
 <path d="M76 50 q7-5 13-1 M99 49 q7-4 13 1" fill="none" stroke="#fff" stroke-width="4.5" stroke-linecap="round"/>
 <circle cx="94" cy="68" r="5.5" fill="#e87a5f"/>
 <path d="M82 80 Q94 88 106 80" fill="none" stroke="#a34a2e" stroke-width="3.5" stroke-linecap="round"/>
 <!-- moustache -->
 <path d="M94 78 Q80 72 72 80 Q82 88 94 84 Q106 88 116 80 Q108 72 94 78Z" fill="#fff"/>
 <!-- hat -->
 <path d="M62 44 Q70 8 112 10 Q140 12 146 34 Q122 22 94 24 Q70 26 62 44Z" fill="#d92b1f"/>
 <path d="M112 10 Q146 8 152 34" fill="none" stroke="#d92b1f" stroke-width="15" stroke-linecap="round"/>
 <circle cx="154" cy="40" r="10" fill="#fff"/>
 <rect x="60" y="38" width="70" height="14" rx="7" fill="#fff"/>
 <!-- sparkles -->
 <path class="twinkle" d="M164 22 l2.5 6 6 2.5-6 2.5-2.5 6-2.5-6-6-2.5 6-2.5Z" fill="#ffb020"/>
 <path class="twinkle t2" d="M18 118 l2 5 5 2-5 2-2 5-2-5-5-2 5-2Z" fill="#7fd4ff"/>
 <path class="twinkle t3" d="M160 132 l2 5 5 2-5 2-2 5-2-5-5-2 5-2Z" fill="#ff5a3c"/>
</svg><div class="radar-copy"><b>Santa on radar watch</b><br>● coral = trap clause contact<br>● sky = friendly terms<br>sweep: Box → Sprite → Box</div></div>
 </div>
 <div class="dossier-wrap">
  <div class="tabs" id="tabs">
   <button class="tab active" data-k="gym">Exhibit A · Gym trap</button>
   <button class="tab" data-k="saas">Exhibit B · SaaS</button>
   <button class="tab" data-k="hosting">Exhibit C · Friendly</button>
   <button class="tab" data-k="insurance">Exhibit D · Insurance</button>
  </div>
  <div class="dossier" id="dossier">
   <div class="string"></div>
   <div class="file-no"><span>Radar contact — contract</span><span id="fileno">№ A</span></div>
   <h2 id="dname">FitLife Gym membership</h2>
   <div class="party" id="dparty">the fine print, annotated</div>
   <div class="clause" id="dtext"></div>
   <div class="stamp" id="stamp">Trapped</div>
  </div>
  <p class="small" style="margin-top:14px">Tap a signal on the Verdict sheet — the clause lights up here. Sample contracts are fictional.</p>
 </div>
</header>

</section>
<section class="sheet" id="sheet-verdict">
<div class="ticker"><div id="tick"></div></div>

<section class="stage reveal" id="stage">
 <div class="kicker">Departure board · verdict</div>
 <div class="stage-head">
  <div class="dial"><svg viewBox="0 0 200 200"><circle cx="100" cy="100" r="86" fill="none" stroke="#ffffff33" stroke-width="13"/><circle id="dialarc" cx="100" cy="100" r="86" fill="none" stroke="#ff5a3c" stroke-width="13" stroke-linecap="round" stroke-dasharray="540" stroke-dashoffset="540" /></svg>
  <div class="num"><b id="score">0</b><small>risk / 100</small></div></div>
  <div><div class="verdict" id="verdict">—</div><div class="verdict"><small id="vsub"></small></div></div>
  <div class="countdown"><div class="big" id="cdays">—</div><div class="lbl" id="clbl">days to cancel-by</div></div>
 </div>
 <div class="timeline">
  <div class="tl-track"><span class="tl-dot" id="tldot-today" style="left:2%"></span><span class="tl-dot" id="tldot" style="left:50%"></span><span class="tl-dot red" style="left:98%"></span></div>
  <div class="tl-labels" id="tllabels"></div>
 </div>
 <div class="notes" id="notes"></div>
 <div class="action" id="nextaction"></div>
 <div class="compare" id="compare" aria-label="Compare all exhibits"></div>
 <div class="whatif">
  <h3>What if you’d read it earlier?</h3>
  <p>Drag the notice window. Watch the cancel-by date — and your freedom — move.</p>
  <label>Notice period: <span id="wi-days">90</span> days</label>
  <input type="range" id="wi-range" min="0" max="180" step="5" value="90">
  <div class="wi-out" id="wi-out"></div>
 </div>
</section>

</section>
<section class="sheet" id="sheet-letter">
<section class="letter-sec reveal">
 <div class="letter-copy">
  <div class="kicker">Exit gate</div>
  <h2>One exit ticket.<br><span style="color:var(--coral)">Stamped, filed, done.</span></h2>
  <p>ClauseClaus drafts the non-renewal notice with the right dates already filled in, then files the report and the letter back into your Box — the full Box → Sprite → Box loop, with the Box token staying in the connector gateway the whole time.</p>
  <div class="row"><button class="btn red" onclick="fileToBox()">File report + letter to Box</button>
  <button class="btn ghost" onclick="copyLetter(this)">Copy letter</button>
  <button class="btn ghost" onclick="downloadLetter()">Download .txt</button></div>
  <div class="personal">
   <input type="text" id="yourname" placeholder="Your name (fills the letter)">
   <input type="text" id="accountid" placeholder="Account / customer ID">
  </div>
  <div class="tone" id="tone">
   <button class="tab active" data-tone="polite">Polite</button>
   <button class="tab" data-tone="firm">Firm</button>
   <button class="tab" data-tone="legal">Formal</button>
  </div>
  <div class="row"><button class="btn ghost" onclick="downloadIcs()">📅 Cancel-by calendar (.ics)</button>
  <button class="btn ghost" onclick="downloadCard()">Verdict card PNG</button></div>
  <p class="small" id="filestat"></p>
 </div>
 <div class="paper"><pre id="letter"></pre><div class="wax">CC</div></div>
</section>

</section>
<section class="sheet" id="sheet-box">
<section class="feed reveal"><div class="feed-in">
 <div>
  <div class="kicker">Bring your own</div>
  <h2>Feed it a contract</h2>
  <p>Paste any agreement text. The agent hunts the renewal clause, the notice window, the price hike and the termination fee — then shows its evidence, quoted.</p>
  <input type="text" id="cname" value="contract.txt" style="margin-bottom:10px">
  <textarea id="ctext" placeholder="Paste contract text here…"></textarea>
  <div class="row"><button class="btn red" onclick="runCustom()">Read the fine print</button></div>
 </div>
 <div>
  <div class="kicker">Or straight from Box</div>
  <h2>The loop</h2>
  <div class="route"><span class="node">Box</span><span class="wire"></span><span class="node">Sprite agent</span><span class="wire"></span><span class="node">Box</span></div>
  <p>Contracts are pulled through the Sprites connector, read on the Sprite, and the verdict is filed back. Credentials never enter the agent's home.</p>
  <div class="row"><button class="btn ghost" onclick="boxList()">List Box root folder</button></div>
  <div id="boxlist" class="small" style="margin-top:14px"></div>
  <div class="kicker" style="margin-top:26px">Agent activity</div>
  <div class="audit" id="audit">No activity yet this session.</div>
  <div class="row"><button class="btn ghost" onclick="loadAudit()">Refresh activity</button></div>
 </div>
</div></section>

<section class="faq reveal">
 <div class="kicker">Radar blind spots · honest limits</div>
 <details><summary>Does it read PDFs and scans?</summary><p>Text contracts today. PDFs/scans need extraction first — paste the text, or keep a .txt copy beside the original in Box. It will never pretend it read a file it could not parse.</p></details>
 <details><summary>Is the risk score legal advice?</summary><p>No. It is an explainable heuristic: every point is tied to a quoted clause you can read yourself. The letter is a draft to review before sending.</p></details>
 <details><summary>Where does my Box token live?</summary><p>In the Sprites connector gateway, outside the Sprite. The agent calls Box through the gateway and never holds the credential — that is the whole point of the loop.</p></details>
 <details><summary>What if no cancel-by date is found?</summary><p>It says so plainly instead of inventing one. Add the renewal date or notice period to the text and run it again.</p></details>
</section>
</section>

<section class="sheet" id="sheet-guide"><div class="guide">
 <div class="kicker">Santa's tutorial · 60 seconds</div>
 <h2>How to use ClauseClaus</h2>
 <p class="lede">Follow the four sheets in order. Santa reads the fine print so a contract cannot quietly renew itself.</p>
 <div class="guide-steps">
  <button class="gstep" onclick="showSheet('dossier')"><span class="gnum">1</span><b>Dossier — pick a contract</b><p>Choose Exhibit A–D to try a sample, or go to Box to paste/list your own contract. Highlighted clauses are the evidence.</p></button>
  <button class="gstep" onclick="showSheet('verdict')"><span class="gnum">2</span><b>Verdict — see the trap</b><p>Check risk score, verdict, countdown and the exact cancel-by date. Tap a charge to light up its clause in the Dossier.</p></button>
  <button class="gstep" onclick="showSheet('letter')"><span class="gnum">3</span><b>Letter — prepare escape</b><p>Add your name/account, choose Polite, Firm or Formal, then copy/download the letter or save the cancel-by calendar file.</p></button>
  <button class="gstep" onclick="showSheet('box')"><span class="gnum">4</span><b>Box — file the loop</b><p>List Box, analyze a file, then file report + letter back to Box. Your Box token stays in the connector gateway.</p></button>
 </div>
 <div class="row"><button class="btn red" onclick="startCoach(true)">▶ Replay Santa coach</button><button class="btn ghost" onclick="showSheet('dossier')">Start at Dossier →</button></div>
 <p class="small">Tip: use the top menu, Prev/Next, arrow keys, or swipe on mobile. Samples are fictional; review the letter before sending. Not legal advice.</p>
</div></section>
<div class="pager"><button class="btn ghost" id="prevbtn">← Prev sheet</button><button class="btn red" id="nextbtn">Next sheet →</button></div>
</main>

<div class="coach" id="coach" role="dialog" aria-modal="true" aria-labelledby="coach-title">
 <div class="coach-card"><div class="coach-top"><div class="santa-mini" aria-hidden="true"></div>
 <div><div class="kicker">Santa guide</div><h2 id="coach-title">Ho ho — start here</h2></div></div>
 <p id="coach-text"></p><div class="coach-dots" id="coach-dots"></div>
 <div class="coach-actions"><button class="btn ghost" onclick="closeCoach()">Skip</button>
 <button class="btn ghost" id="coach-back" onclick="coachStep(-1)">← Back</button>
 <button class="btn red" id="coach-next" onclick="coachStep(1)">Next →</button></div></div></div>
<footer><span>ClauseClaus · Fly.io Sprite + Box connector</span><span>Not legal advice · samples fictional</span></footer>
<script>
const $=id=>document.getElementById(id);let last=null,samples=null,curText='';
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function j(u,o){const r=await fetch(u,o);const d=await r.json();if(!r.ok)throw new Error(d.error||r.status);return d}
const tick='Radar contact ✦ Auto-renew tracked ✦ Cancel-by on the board ✦ Exit ticket stamped ✦ Filed back to Box ✦ Token never on the Sprite ✦ ';
$('tick').textContent=tick.repeat(4);
j('/api/box/status').then(d=>{$('boxbadge').textContent=d.configured?'Box connector attached':'Box demo mode'}).catch(()=>{});
async function sample(k){samples=samples||await j('/api/samples');
 document.querySelectorAll('.tab').forEach(t=>t.classList.toggle('active',t.dataset.k===k));
 $('fileno').textContent='№ '+({gym:'A',saas:'B',hosting:'C',insurance:'D'}[k]||'—');
 const d=await j('/api/analyze',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:samples[k][0],text:samples[k][1]})});
 show(d,samples[k][1])}
document.querySelectorAll('.tab').forEach(t=>t.onclick=()=>sample(t.dataset.k));
async function runCustom(){const text=$('ctext').value;if(!text.trim())return;
 document.querySelectorAll('.tab').forEach(t=>t.classList.remove('active'));$('fileno').textContent='№ —';
 const d=await j('/api/analyze',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:$('cname').value,text})});
 show(d,text);showSheet('verdict')}
function annotate(text,findings){let html=esc(text);
 findings.forEach((f,i)=>{const ev=esc(f.evidence);if(ev&&html.includes(ev))html=html.replace(ev,`<mark data-i="${i}">${ev}</mark>`)});
 return html}
function show(d,text){last=d;curText=text;
 $('dname').textContent=d.name;$('dparty').textContent=d.party?('counterparty: '+d.party):'the fine print, annotated';
 $('dtext').innerHTML=annotate(text,d.findings);
 const st=$('stamp');st.textContent=d.verdict;st.classList.remove('on');void st.offsetWidth;st.classList.add('on');
 const col=d.score>=70?'#ff5a3c':d.score>=45?'#e07b00':'#0a9d6e';
 $('verdict').innerHTML=`<span style="color:${col}">${esc(d.verdict)}</span>`;
 $('vsub').textContent=(d.reasons.join(' · ')||'No trap clauses detected.')+(d.amounts.length?` Amounts in play: $${d.amounts.join(', $')}.`:'');
 const arc=$('dialarc');arc.style.stroke=col;arc.style.strokeDashoffset=540-(540*d.score/100);
 let n=0;const iv=setInterval(()=>{n+=Math.max(1,Math.round(d.score/28));if(n>=d.score){n=d.score;clearInterval(iv)}$('score').textContent=n},30);
 if(d.days_left===null){$('cdays').textContent='—';$('clbl').textContent='no cancel-by found'}
 else if(d.days_left<0){$('cdays').textContent=Math.abs(d.days_left);$('cdays').style.color='#ff5a3c';$('clbl').textContent='days too late — already trapped'}
 else{$('cdays').textContent=d.days_left;$('cdays').style.color='';$('clbl').textContent='days to cancel-by'}
 const marks=[['Today',d.today,''],['Cancel by',d.cancel_by||'unknown','mid'],['It renews',d.renewal||'unknown','end']];
 if(d.cancel_by&&d.cancel_by<d.today){marks[0]=['Cancel by',d.cancel_by,''];marks[1]=['Today',d.today,'mid']}
 $('tllabels').innerHTML=marks.map(m=>`<div class="${m[2]}">${m[0]}<b>${m[1]}</b></div>`).join('');
 if(d.cancel_by&&d.renewal){const t0=new Date(d.today),t1=new Date(d.cancel_by),t2=new Date(d.renewal);
  const lo=Math.min(t0,t1),span=Math.max(1,t2-lo),pos=t=>Math.min(97,Math.max(3,((t-lo)/span)*100));
  $('tldot').style.left=pos(t1)+'%';$('tldot-today').style.left=pos(t0)+'%'}
 const pts={'Auto-renewal clause':'+30','Notice period':d.notice_days>=60?'+20':'+12','Price can increase':'+15','Termination fee':'+15','Lock-in':'+10'};
 $('notes').innerHTML=d.findings.map((f,i)=>`<div class="note" data-i="${i}" tabindex="0"><div class="kind ${f.kind}">${f.kind==='danger'?'Charge':f.kind==='warn'?'Warning':'Note'} ${String(i+1).padStart(2,'0')}</div><div><h3>${esc(f.title)}</h3><p>“${esc(f.evidence)}”</p></div><div class="pts">${pts[f.title]||''}</div></div>`).join('')||'<div class="note"><div class="kind info">Clean</div><div><h3>No trap clauses found</h3><p>This one lets you leave. Rare. Frame it.</p></div><div class="pts">+0</div></div>';
 document.querySelectorAll('.note[data-i]').forEach(el=>{const act=()=>{document.querySelectorAll('.note').forEach(x=>x.classList.remove('active'));el.classList.add('active');
   document.querySelectorAll('#dtext mark').forEach(m=>m.classList.toggle('hot',m.dataset.i===el.dataset.i));
   const m=document.querySelector(`#dtext mark[data-i="${el.dataset.i}"]`);if(m)m.scrollIntoView({block:'center',behavior:'smooth'})};
  el.onclick=act;el.onkeydown=e=>{if(e.key==='Enter')act()}});
 $('letter').textContent=d.letter;$('filestat').textContent=''}
async function fileToBox(){if(!last)return;try{const d=await j('/api/box/upload-report',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:last.name,report_md:last.report_md,letter:last.letter})});
 $('filestat').textContent='Filed to Box: '+d.files.map(f=>f.name+' (id '+f.id+')').join(', ')}catch(e){$('filestat').textContent='Box says: '+e.message}}
function copyLetter(btn){if(!last)return;navigator.clipboard.writeText(last._letter||last.letter);btn.textContent='Copied ✓';setTimeout(()=>btn.textContent='Copy letter',1600)}
function downloadLetter(){if(!last)return;const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([last._letter||last.letter],{type:'text/plain'}));a.download='clauseclaus-cancel-letter.txt';a.click()}
async function boxList(){try{const d=await j('/api/box/list');
 $('boxlist').innerHTML=d.entries.map(e=>e.type==='file'?`📄 ${esc(e.name)} <button class="tab" style="padding:4px 12px" onclick="boxAnalyze('${esc(e.id)}','${esc(e.name)}')">analyze</button>`:`📁 ${esc(e.name)}`).join('<br>')||'Box root is empty.'}
 catch(e){$('boxlist').textContent='Box says: '+e.message}}
async function boxAnalyze(id,name){const d=await j('/api/box/analyze',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({file_id:id,name})});
 show(d,'(pulled from Box — '+name+')');showSheet('verdict')}
const io=new IntersectionObserver(es=>es.forEach(e=>{if(e.isIntersecting)e.target.classList.add('in')}),{threshold:.08});
document.querySelectorAll('.reveal').forEach(el=>io.observe(el));
(function snow(){const c=$('snow'),x=c.getContext('2d');let w,h,flakes=[];
 function size(){w=c.width=innerWidth;h=c.height=innerHeight;flakes=Array.from({length:Math.min(110,w/12)},()=>({x:Math.random()*w,y:Math.random()*h,r:Math.random()*2.2+.6,s:Math.random()*.55+.18,p:Math.random()*6.28}))}
 size();addEventListener('resize',size);
 if(matchMedia('(prefers-reduced-motion: reduce)').matches)return;
 (function draw(t){x.clearRect(0,0,w,h);x.fillStyle='#fbf5e6';
  flakes.forEach(f=>{f.y+=f.s;f.x+=Math.sin(t/1400+f.p)*.35;if(f.y>h+4){f.y=-4;f.x=Math.random()*w}
   x.globalAlpha=.25+f.r*.22;x.beginPath();x.arc(f.x,f.y,f.r,0,6.28);x.fill()});
  requestAnimationFrame(draw)})(0)})();
/* evolution round: compare, what-if, personal letter, ics, card, audit */
let curKey='gym',tone='polite';
async function buildCompare(){samples=samples||await j('/api/samples');
 const keys=Object.keys(samples);const rows=await Promise.all(keys.map(async k=>{
  const d=await j('/api/analyze',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:samples[k][0],text:samples[k][1]})});
  return{k,d}}));
 $('compare').innerHTML=rows.map(({k,d})=>`<button class="cmp ${k===curKey?'active':''}" data-k="${k}"><div class="ex">Exhibit ${{gym:'A',saas:'B',hosting:'C',insurance:'D'}[k]}</div><div class="vd" style="color:${d.score>=70?'#ff5a3c':d.score>=45?'#ffb020':'#0a9d6e'}">${esc(d.verdict)}</div><div class="sc">${d.score}/100 · ${esc(d.name)}</div><div class="cb">cancel by ${d.cancel_by||'—'}<br>${d.exposure?('at stake ~$'+d.exposure.toLocaleString()+'/yr'):''}</div></button>`).join('');
 document.querySelectorAll('.cmp').forEach(el=>el.onclick=()=>{sample(el.dataset.k);showSheet('dossier')})}
const _sample=sample;sample=async k=>{curKey=k;await _sample(k);buildCompare()};
function whatif(){if(!last||!last.renewal)return;const days=+$('wi-range').value;$('wi-days').textContent=days;
 const ren=new Date(last.renewal+'T00:00:00'),cb=new Date(ren-days*864e5),today=new Date(last.today+'T00:00:00');
 const left=Math.round((cb-today)/864e5),iso=cb.toISOString().slice(0,10);
 $('wi-out').innerHTML=`${days}-day notice → cancel by <b>${iso}</b> · `+(left<0?`<span style="color:#ff5a3c">${Math.abs(left)} days too late</span>`:`<span style="color:#0a9d6e">${left} days of freedom left</span>`)}
$('wi-range').addEventListener('input',whatif);
function renderLetter(){if(!last)return;let t=last.letter;
 const n=$('yourname').value.trim(),a=$('accountid').value.trim();
 if(n)t=t.replace('[Your name]',n);if(a)t=t.replace('[Account / customer ID]','Account: '+a);
 if(tone==='firm')t=t.replace('Please treat this message as formal notice','This is formal notice').replace('Please confirm in writing','Confirm in writing');
 if(tone==='legal')t=t.replace('Hello ','Dear ')+'\n\nI reserve all rights in respect of charges levied after the term end.';
 $('letter').textContent=t;last._letter=t}
['yourname','accountid'].forEach(id=>$(id).addEventListener('input',renderLetter));
document.querySelectorAll('#tone .tab').forEach(b=>b.onclick=()=>{tone=b.dataset.tone;
 document.querySelectorAll('#tone .tab').forEach(x=>x.classList.toggle('active',x===b));renderLetter()});
const _show=show;show=(d,text)=>{_show(d,text);
 $('nextaction').innerHTML='<b>Next move</b>'+esc(d.next_action||'');
 if(d.exposure)$('vsub').textContent+=' At stake if it renews: ~$'+d.exposure.toLocaleString()+' a year.';
 if(d.notice_days){$('wi-range').value=Math.min(180,d.notice_days)}whatif();renderLetter();loadAudit()};
function downloadIcs(){if(!last||!last.cancel_by){$('filestat').textContent='No cancel-by date to calendar.';return}
 const dt=last.cancel_by.replaceAll('-','');
 const ics=['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//ClauseClaus//EN','BEGIN:VEVENT',
  'UID:clauseclaus-'+dt+'@sprite','DTSTART;VALUE=DATE:'+dt,
  'SUMMARY:Cancel by today — '+last.name,
  'DESCRIPTION:Send the ClauseClaus non-renewal letter before this date. Renewal: '+(last.renewal||'unknown'),
  'BEGIN:VALARM','TRIGGER:-P7D','ACTION:DISPLAY','DESCRIPTION:One week to cancel-by','END:VALARM',
  'END:VEVENT','END:VCALENDAR'].join('\r\n');
 const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([ics],{type:'text/calendar'}));
 a.download='clauseclaus-cancel-by.ics';a.click()}
function downloadCard(){if(!last)return;const c=document.createElement('canvas');c.width=1200;c.height=630;
 const x=c.getContext('2d');x.fillStyle='#04135c';x.fillRect(0,0,1200,630);
 x.fillStyle='#ffffff';x.fillRect(700,70,420,490);
 x.fillStyle='#ff5a3c';x.font='900 44px system-ui';x.save();x.translate(910,300);x.rotate(-.22);
 x.strokeStyle='#ff5a3c';x.lineWidth=5;x.strokeRect(-190,-52,380,104);x.textAlign='center';
 x.fillStyle='#ff5a3c';x.fillText(last.verdict,0,16);x.restore();
 x.textAlign='left';x.fillStyle='#7fd4ff';x.font='20px monospace';x.fillText('CLAUSECLAUS · RENEWAL RADAR',70,110);
 x.fillStyle='#fbf5e6';x.font='900 92px system-ui';x.fillText(last.score+'/100',70,230);
 x.font='700 38px system-ui';x.fillStyle='#7fd4ff';x.fillText(last.name,70,300);
 x.fillStyle='#d7e4ff';x.font='30px system-ui';
 x.fillText('Cancel by: '+(last.cancel_by||'unknown'),70,380);
 x.fillText('It renews: '+(last.renewal||'unknown'),70,435);
 x.font='20px monospace';x.fillStyle='#7fd4ff';x.fillText('IT RENEWS ITSELF. WE READ IT FIRST.',70,540);
 const a=document.createElement('a');a.href=c.toDataURL('image/png');a.download='clauseclaus-verdict.png';a.click()}
async function loadAudit(){try{const d=await j('/api/audit');
 $('audit').innerHTML=d.audit.slice().reverse().map(e=>`<b>${esc(e.at.slice(11))}</b> ${esc(e.event)} ${esc(e.detail)}`).join('<br>')||'No activity yet this session.'}catch(e){}}
document.addEventListener('keydown',e=>{if(/INPUT|TEXTAREA/.test(document.activeElement.tagName))return;
 const map={'1':'gym','2':'saas','3':'hosting','4':'insurance'};if(map[e.key])sample(map[e.key])});
/* sheets navigation */
const SHEETS=['dossier','verdict','letter','box','guide'];let curSheet='dossier';
function showSheet(name){if(!SHEETS.includes(name))name='dossier';curSheet=name;
 document.querySelectorAll('.sheet').forEach(el=>el.classList.toggle('active',el.id==='sheet-'+name));
 document.querySelectorAll('.mbtn').forEach(b=>b.classList.toggle('active',b.dataset.sheet===name));
 $('menubadge').textContent='Sheet '+(SHEETS.indexOf(name)+1)+' / 5 · '+name;
 $('prevbtn').style.display=SHEETS.indexOf(name)===0?'none':'';
 $('nextbtn').style.display=SHEETS.indexOf(name)===4?'none':'';
 history.replaceState(null,'','#/'+name);window.scrollTo({top:0,behavior:'instant'})}
document.querySelectorAll('.mbtn').forEach(b=>b.onclick=()=>showSheet(b.dataset.sheet));
$('nextbtn').onclick=()=>showSheet(SHEETS[Math.min(4,SHEETS.indexOf(curSheet)+1)]);
$('prevbtn').onclick=()=>showSheet(SHEETS[Math.max(0,SHEETS.indexOf(curSheet)-1)]);
document.addEventListener('keydown',e=>{if(/INPUT|TEXTAREA/.test(document.activeElement.tagName))return;
 if(e.key==='ArrowRight')$('nextbtn').click();if(e.key==='ArrowLeft')$('prevbtn').click()});
let tx=null;document.addEventListener('touchstart',e=>tx=e.touches[0].clientX,{passive:true});
document.addEventListener('touchend',e=>{if(tx===null)return;const dx=e.changedTouches[0].clientX-tx;tx=null;
 if(Math.abs(dx)>90)(dx<0?$('nextbtn'):$('prevbtn')).click()},{passive:true});

/* first-visit Santa coach */
const COACH=[
 ['dossier','1 · Dossier','Pick Exhibit A–D for a sample contract. The highlighted fine print is the evidence Santa found.'],
 ['verdict','2 · Verdict','See the risk score and exact cancel-by date. Tap any charge to jump back and light up its clause.'],
 ['letter','3 · Letter','Fill your name/account, choose a tone, then copy or download your escape letter and calendar reminder.'],
 ['box','4 · Box','Paste your own contract or list Box, analyze a file, and file the report + letter back into Box.'],
 ['guide','You are ready','Replay this tutorial anytime from the Guide sheet in the top menu. Ho ho — no silent renewals.']];
let coachI=0;
function renderCoach(){const c=COACH[coachI];showSheet(c[0]);$('coach-title').textContent=c[1];$('coach-text').textContent=c[2];
 $('coach-dots').innerHTML=COACH.map((_,i)=>`<i class="${i<=coachI?'on':''}"></i>`).join('');
 $('coach-back').style.visibility=coachI?'visible':'hidden';
 $('coach-next').textContent=coachI===COACH.length-1?'Start using ClauseClaus':'Next →'}
function startCoach(force){coachI=0;$('coach').classList.add('open');renderCoach()}
function closeCoach(){$('coach').classList.remove('open');try{localStorage.setItem('clauseclaus-coach','done')}catch(e){}}
function coachStep(d){if(d>0&&coachI===COACH.length-1){closeCoach();showSheet('dossier');return}
 coachI=Math.max(0,Math.min(COACH.length-1,coachI+d));renderCoach()}
try{if(!localStorage.getItem('clauseclaus-coach')&&!location.hash.includes('guide'))setTimeout(()=>startCoach(),450)}catch(e){}
showSheet(location.hash.replace('#/','').replace('#sheet-','').replace('#','')||'dossier');
sample('gym');
</script></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def _json(self, code, obj): self._send(code, json.dumps(obj))
    def _body(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n) or b"{}")
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/": self._send(200, PAGE, "text/html; charset=utf-8")
        elif u.path == "/healthz": self._json(200, {"ok": True, "box_configured": BOX.configured})
        elif u.path == "/api/samples": self._json(200, SAMPLES)
        elif u.path == "/api/box/status": self._json(200, {"configured": BOX.configured,
            "note": "Box token lives in the Sprites connector, never on this Sprite"})
        elif u.path == "/api/audit": self._json(200, {"audit": AUDIT})
        elif u.path == "/api/box/list":
            try:
                folder = parse_qs(u.query).get("folder", ["0"])[0]
                entries = BOX.list_folder(folder); audit("box.list", folder)
                self._json(200, {"entries": entries})
            except BoxError as e: self._json(502, {"error": str(e)})
        else: self._json(404, {"error": "not found"})
    def do_POST(self):
        u = urlparse(self.path)
        try:
            d = self._body()
            if u.path == "/api/analyze":
                r = analyze(d.get("text", ""), d.get("name", "contract.txt"))
                audit("analyze", r["name"]); self._json(200, r)
            elif u.path == "/api/box/analyze":
                text = BOX.download_text(str(d["file_id"])); audit("box.download", str(d["file_id"]))
                self._json(200, analyze(text, d.get("name", "box-file.txt")))
            elif u.path == "/api/box/upload-report":
                base = re.sub(r"[^A-Za-z0-9._-]+", "-", d.get("name", "contract")).strip("-") or "contract"
                f1 = BOX.upload(f"clauseclaus-report-{base}.md", d["report_md"])
                f2 = BOX.upload(f"clauseclaus-cancel-letter-{base}.txt", d["letter"])
                audit("box.upload", base); self._json(200, {"files": [f1, f2]})
            else: self._json(404, {"error": "not found"})
        except BoxError as e: self._json(502, {"error": str(e)})
        except Exception as e: self._json(400, {"error": str(e)})

if __name__ == "__main__":
    print(f"ClauseClaus on :{PORT} box_configured={BOX.configured}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
