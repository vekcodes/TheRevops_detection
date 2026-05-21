"""
TheRevOps detector — HubSpot-focused sequence router.

Given a website URL, returns:
  - HubSpot artifact breakdown (tracking, forms, chatbot, meetings, CTA, CMS, video)
  - Competing CRM / MA detection (Salesforce, Marketo, Pardot, Dynamics, Pipedrive)
  - Per-sequence routing for S1–S7: which are ready from the website alone,
    which need external enrichment (Apollo/Clay/LinkedIn) and what fields.

Sequences (from the copies):
  S1 - Tech Stack Mismatch         (HubSpot + competing CRM)              -> web only
  S2 - New Hire First 90 Days      (role start <90d)                      -> needs Apollo
  S3 - Job Desc                    (open HubSpot/RevOps role)             -> needs Apollo
  S4 - HubSpot Tier Upgrade Proxy  (HubSpot + headcount 100+)             -> needs Apollo (headcount)
  S5 - VP Sales / CRO Reporting    (HubSpot + VP Sales/CRO contact)       -> needs Apollo (title)
  S6 - Multi-Hub Complexity        (2+ HubSpot artifacts)                 -> web only
  S7 - Compounding Mess            (HubSpot + headcount 51-1000 + industry) -> needs Apollo
"""

from http.server import BaseHTTPRequestHandler
import json
import urllib.request
import urllib.parse
import urllib.error
import re
import ssl
import datetime


# --- HubSpot artifacts: finer-grained than the generic "HubSpot" bucket ---
HUBSPOT_ARTIFACTS = {
    "tracking": [
        "js.hs-scripts.com",
        "js.hs-analytics.net",
        "js.hubspot.com/track",
        "_hsq",
        "_hsp",
        "hs-script-loader",
        "hsforms-cb",
    ],
    "forms": [
        "js.hsforms.net",
        "hsforms.com",
        "hbspt.forms.create",
        "hbspt.forms",
        "hs-form-iframe",
    ],
    "chatbot": [
        "js.usemessages.com",
        "hbspt.chat",
        "js.hs-banner.com",
        "hs-messages",
        "hubspotconversations",
    ],
    "meetings": [
        "meetings.hubspot.com",
        "meetings-eu1.hubspot.com",
        "hs-meetings",
        "meetings.hsforms.net",
    ],
    "cta": [
        "cta-redirect.hubspot.com",
        "cta-service.hscta.net",
        "hs-cta-",
        "no-cache.hubspot.com/cta",
    ],
    "cms": [
        "hubspot.com/hubfs",
        "hs-sites.com",
        "f.hubspotusercontent",
        "hs-banner.com",
    ],
    "video": [
        "hubspotvideo.com",
        "play.hubspotvideo.com",
        "vid.us",
    ],
    "popup": [
        "hbspt.cta.load",
        "hs-cta-wrapper",
    ],
}


# --- Competing CRMs / MA platforms (the OTHER_TOOL variable for S1) ---
COMPETING_STACKS = {
    "Salesforce": [
        "salesforce.com",
        "force.com",
        "lightning.force.com",
        "salesforce-sites.com",
        "salesforceliveagent",
        "live-agent",
        "sfdcstatic.com",
        "my.salesforce.com",
    ],
    "Marketo": [
        "marketo.com",
        "mktoresp.com",
        "munchkin.js",
        "mktoForms2",
        "marketo-forms",
        "app-sjqe.marketo.com",
    ],
    "Pardot": [
        "pardot.com",
        "pi.pardot.com",
        "piAId",
        "piCId",
        "pd.salesforce.com",
        "go.pardot.com",
    ],
    "Microsoft Dynamics": [
        "crm.dynamics.com",
        "dynamics.com",
        "dynamics365",
        "mscrm",
        "powerappsportals.com",
        "customervoice.microsoft.com",
        "mod.crm.dynamics.com",
        "d365",
    ],
    "Pipedrive": [
        "pipedrive.com",
        "leadbooster.pipedrive.com",
        "pipedrivewebforms.com",
        "webforms.pipedrive.com",
    ],
}


# --- Target-role keywords for S3 (job-postings page scrape, best-effort) ---
JOB_TITLE_KEYWORDS = [
    "hubspot admin",
    "hubspot administrator",
    "revops",
    "rev ops",
    "revenue operations",
    "sales operations",
    "sales ops",
    "marketing operations",
    "marketing ops",
    "crm manager",
    "crm administrator",
    "marketing automation",
]

CAREERS_PATH_HINTS = [
    "/careers",
    "/career",
    "/jobs",
    "/join-us",
    "/join",
    "/work-with-us",
    "/open-positions",
]


LANDING_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>TheRevOps detector &mdash; API</title>
  <style>
    :root { color-scheme: light dark; }
    * { box-sizing: border-box; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Oxygen, Ubuntu, sans-serif;
      max-width: 880px; margin: 0 auto; padding: 32px 20px 80px; line-height: 1.55;
      color: #1a1a1a; background: #fafaf7;
    }
    h1 { font-size: 1.8rem; margin: 0 0 4px; }
    h2 { font-size: 1.15rem; margin: 32px 0 8px; border-bottom: 1px solid #e5e5e0; padding-bottom: 4px; }
    .sub { color: #666; margin-top: 0; }
    code, pre { font-family: "SF Mono", Menlo, Consolas, monospace; font-size: 0.9rem; }
    code { background: #ececea; padding: 2px 6px; border-radius: 4px; }
    pre {
      background: #1f2024; color: #e9e9e6; padding: 14px 16px; border-radius: 8px;
      overflow-x: auto; line-height: 1.4;
    }
    table { border-collapse: collapse; width: 100%; margin: 8px 0 16px; font-size: 0.95rem; }
    th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #e5e5e0; vertical-align: top; }
    th { background: #f0efeb; font-weight: 600; }
    .form { display: flex; gap: 8px; margin: 14px 0 6px; flex-wrap: wrap; }
    .form input[type=text] { flex: 1 1 320px; padding: 10px 12px; border: 1px solid #cdcdc8; border-radius: 6px; font-size: 1rem; }
    .form label { display: inline-flex; align-items: center; gap: 6px; font-size: 0.9rem; color: #444; }
    .form button { padding: 10px 18px; border: 0; background: #ff6a00; color: white; border-radius: 6px; font-weight: 600; cursor: pointer; font-size: 1rem; }
    .form button:hover { background: #e75f00; }
    .hint { font-size: 0.85rem; color: #666; margin-top: 4px; }
    .badge { display: inline-block; font-size: 0.72rem; padding: 2px 8px; border-radius: 999px; background: #e7f1ff; color: #0a4cad; margin-left: 6px; vertical-align: middle; }
    .ok { color: #1f7a3a; } .warn { color: #a86600; } .no { color: #9a2828; }
    a { color: #0a4cad; }
    @media (prefers-color-scheme: dark) {
      body { color: #e8e8e3; background: #15161a; }
      code { background: #2a2c33; color: #f0f0eb; }
      h2 { border-bottom-color: #2a2c33; }
      th { background: #1f2024; }
      th, td { border-bottom-color: #2a2c33; }
      .form input[type=text] { background: #1f2024; color: #e8e8e3; border-color: #2a2c33; }
      .sub, .hint { color: #aaa; }
    }
  </style>
</head>
<body>
  <h1>TheRevOps detector <span class="badge">v1.0</span></h1>
  <p class="sub">A HubSpot-focused tech-stack detector that routes prospects into cold-email sequences S1&ndash;S7.</p>

  <h2>Try it</h2>
  <form class="form" onsubmit="return runScan(event)">
    <input type="text" id="targetUrl" placeholder="https://example.com" value="https://www.hubspot.com" />
    <label><input type="checkbox" id="careers" /> scan careers pages</label>
    <button type="submit">Run</button>
  </form>
  <div class="hint">Output appears below as JSON. Careers scan is slower and may time out on Vercel Hobby plan.</div>
  <pre id="out" style="min-height: 60px;">Ready.</pre>

  <h2>Endpoints</h2>
  <table>
    <tr><th>Method</th><th>Path</th><th>Description</th></tr>
    <tr><td>GET</td><td><code>/api/therevops?url=&lt;site&gt;</code></td><td>TheRevOps detector. Returns HubSpot artifacts, competing CRMs, and S1&ndash;S7 sequence routing.</td></tr>
    <tr><td>GET</td><td><code>/api/therevops?url=&lt;site&gt;&amp;careers=1</code></td><td>Also scrapes <code>/careers</code> &amp; <code>/jobs</code> for HubSpot/RevOps roles (for sequence S3).</td></tr>
    <tr><td>GET</td><td><code>/api/scrape?url=&lt;site&gt;</code></td><td>Generic detector &mdash; 400+ marketing tools across 26 categories.</td></tr>
    <tr><td>GET</td><td><code>/api/info</code></td><td>Metadata about the generic scraper.</td></tr>
  </table>

  <h2>What it detects</h2>
  <p><strong>HubSpot artifacts</strong> (8 buckets): tracking, forms, chatbot, meetings, CTA, CMS, video, popup.<br/>
  <strong>Competing CRMs / MA</strong>: Salesforce, Marketo, Pardot, Microsoft Dynamics, Pipedrive.</p>

  <h2>Sequences</h2>
  <table>
    <tr><th>Seq</th><th>Gate (data point)</th><th>Web-extractable?</th></tr>
    <tr><td>S1 &mdash; Tech Stack Mismatch</td><td>HubSpot + competing CRM</td><td class="ok">Yes</td></tr>
    <tr><td>S2 &mdash; New Hire 90d</td><td>Role start &lt;90d</td><td class="no">No &mdash; needs Apollo</td></tr>
    <tr><td>S3 &mdash; Job Desc</td><td>Open HubSpot/RevOps role</td><td class="warn">Best-effort via careers page</td></tr>
    <tr><td>S4 &mdash; Tier Upgrade Proxy</td><td>HubSpot + headcount 100+</td><td class="warn">HubSpot only; headcount via Apollo</td></tr>
    <tr><td>S5 &mdash; VP Reporting Pain</td><td>HubSpot + VP Sales / CRO contact</td><td class="warn">HubSpot only; title via Apollo</td></tr>
    <tr><td>S6 &mdash; Multi-Hub Complexity</td><td>2+ HubSpot artifacts</td><td class="ok">Yes</td></tr>
    <tr><td>S7 &mdash; Compounding Mess (fallback)</td><td>HubSpot + headcount 51&ndash;1000 + industry</td><td class="warn">HubSpot only; rest via Apollo</td></tr>
  </table>

  <h2>Example response (shortened)</h2>
  <pre>{
  "success": true,
  "url": "https://www.hubspot.com",
  "detection": {
    "hubspot": {
      "detected": true,
      "artifact_count": 3,
      "artifacts": {
        "tracking": ["js.hs-analytics.net", "_hsq", "hs-script-loader"],
        "chatbot":  ["js.hs-banner.com"],
        "cms":      ["hubspot.com/hubfs", "hs-banner.com"]
      }
    },
    "competing_stacks": {}
  },
  "sequences": {
    "S6_multi_hub_complexity": {
      "ready": true,
      "evidence": { "artifact_count": 3, "artifacts": ["tracking","chatbot","cms"] },
      "needs_enrichment": ["FIRST_NAME", "COMPANY"]
    }
  },
  "recommended_sequence": "S6_multi_hub_complexity"
}</pre>

  <h2>Programmatic use</h2>
  <pre>curl "https://&lt;your-deploy&gt;.vercel.app/api/therevops?url=https://hubspot.com"
curl "https://&lt;your-deploy&gt;.vercel.app/api/therevops?url=https://hubspot.com&amp;careers=1"</pre>

  <p class="hint">Need JSON for this landing page? Append <code>?format=json</code> to the root URL.</p>

  <script>
    async function runScan(e) {
      e.preventDefault();
      const url = document.getElementById('targetUrl').value.trim();
      const careers = document.getElementById('careers').checked ? '1' : '0';
      const out = document.getElementById('out');
      if (!url) { out.textContent = 'Enter a URL first.'; return false; }
      out.textContent = 'Scanning ' + url + '...';
      try {
        const res = await fetch('/api/therevops?url=' + encodeURIComponent(url) + '&careers=' + careers);
        const data = await res.json();
        out.textContent = JSON.stringify(data, null, 2);
      } catch (err) {
        out.textContent = 'Error: ' + err.message;
      }
      return false;
    }
  </script>
</body>
</html>"""


# ---------- helpers ----------

def fetch_website(url, timeout=20):
    if not url.startswith("http"):
        url = "https://" + url

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.5",
        "Accept-Encoding": "identity",
    }

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        final_url = resp.geturl()
        body = resp.read().decode("utf-8", errors="ignore")
    return final_url, body


def extract_meta(html):
    meta = {}
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    if m:
        meta["title"] = re.sub(r"\s+", " ", m.group(1)).strip()[:200]
    m = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']', html, re.IGNORECASE)
    if not m:
        m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']description["\']', html, re.IGNORECASE)
    if m:
        meta["description"] = m.group(1).strip()[:500]
    m = re.search(r'<meta[^>]+property=["\']og:site_name["\'][^>]+content=["\']([^"\']+)["\']', html, re.IGNORECASE)
    if m:
        meta["site_name"] = m.group(1).strip()
    return meta


def extract_scripts(html):
    srcs = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', html, re.IGNORECASE)
    inline = re.findall(r"<script[^>]*>(.*?)</script>", html, re.DOTALL | re.IGNORECASE)
    inline_clean = [s.strip()[:600] for s in inline if s.strip()]
    return srcs, inline_clean


def find_internal_links(html, base_url):
    """Return same-host links from <a href=...>, deduped."""
    base = urllib.parse.urlparse(base_url)
    found = set()
    for href in re.findall(r'<a[^>]+href=["\']([^"\']+)["\']', html, re.IGNORECASE):
        if href.startswith("#") or href.startswith("mailto:") or href.startswith("tel:"):
            continue
        absolute = urllib.parse.urljoin(base_url, href)
        parsed = urllib.parse.urlparse(absolute)
        if parsed.netloc and parsed.netloc != base.netloc:
            continue
        found.add(absolute.split("#")[0])
    return found


# ---------- detection ----------

def detect_hubspot_artifacts(corpus):
    """Return dict {artifact_name: [matched_patterns]} for artifacts present."""
    text = corpus.lower()
    found = {}
    for artifact, patterns in HUBSPOT_ARTIFACTS.items():
        hits = [p for p in patterns if p.lower() in text]
        if hits:
            found[artifact] = hits
    return found


def detect_competing_stacks(corpus):
    """Return dict {vendor: [matched_patterns]} for competing CRMs/MA present."""
    text = corpus.lower()
    found = {}
    for vendor, patterns in COMPETING_STACKS.items():
        hits = [p for p in patterns if p.lower() in text]
        if hits:
            found[vendor] = hits
    return found


# ---------- careers-page best-effort for S3 ----------

def scrape_careers_for_revops_roles(home_url, home_html, max_pages=2, page_timeout=8):
    """Best-effort: look at home page + linked careers/jobs pages for HubSpot/RevOps job titles."""
    candidates = []
    home_lower = home_html.lower()

    # First, check the home page itself for any matches (rare but possible)
    home_hits = [k for k in JOB_TITLE_KEYWORDS if k in home_lower]

    # Find careers-ish links from the home page
    links = find_internal_links(home_html, home_url)
    careers_links = [
        L for L in links
        if any(hint in L.lower() for hint in CAREERS_PATH_HINTS)
    ]

    # Fall back to guessing common paths if no link found
    if not careers_links:
        base = urllib.parse.urlparse(home_url)
        for hint in ("/careers", "/jobs", "/careers/open-roles"):
            careers_links.append(f"{base.scheme}://{base.netloc}{hint}")

    pages_checked = []
    matched_titles = list(set(home_hits))
    for link in list(careers_links)[:max_pages]:
        try:
            _, page = fetch_website(link, timeout=page_timeout)
            pages_checked.append(link)
            page_lower = page.lower()
            for k in JOB_TITLE_KEYWORDS:
                if k in page_lower and k not in matched_titles:
                    matched_titles.append(k)
        except Exception:
            continue

    return {
        "checked_pages": pages_checked,
        "matched_titles": matched_titles,
    }


# ---------- sequence routing ----------

def build_sequences(hubspot_artifacts, competing_stacks, careers):
    """
    For each S1..S7 emit:
      ready:               bool — all web-extractable signals present
      web_extractable:     bool — could this sequence ever be qualified from web alone?
      variables_resolved:  dict — variables we can fill from web signals
      needs_enrichment:    list — fields the caller must supply (Apollo/Clay/CRM)
      reason:              str  — short human-readable explanation
    """
    has_hubspot = bool(hubspot_artifacts)
    other_crms = [v for v in competing_stacks.keys()
                  if v in {"Salesforce", "Marketo", "Pardot", "Microsoft Dynamics", "Pipedrive"}]

    sequences = {}

    # S1 — Tech Stack Mismatch: HubSpot + competing CRM in page source
    s1_ready = has_hubspot and bool(other_crms)
    sequences["S1_tech_stack_mismatch"] = {
        "ready": s1_ready,
        "web_extractable": True,
        "variables_resolved": (
            {"OTHER_TOOL": other_crms[0]} if s1_ready else {}
        ),
        "needs_enrichment": ["FIRST_NAME", "COMPANY"],  # always from Apollo/CRM
        "reason": (
            f"HubSpot + {other_crms[0]} both present on page"
            if s1_ready
            else ("HubSpot present but no competing CRM detected" if has_hubspot
                  else "HubSpot not detected on page")
        ),
    }

    # S2 — New Hire First 90 Days
    sequences["S2_new_hire_90d"] = {
        "ready": False,
        "web_extractable": False,
        "variables_resolved": {},
        "needs_enrichment": ["FIRST_NAME", "COMPANY", "ROLE", "role_start_date_within_90d"],
        "reason": "Role-start date is not extractable from a website. Use Apollo/LinkedIn/AI-ark.",
    }

    # S3 — Job Desc: HubSpot/RevOps open role
    titles = careers.get("matched_titles", []) if careers else []
    s3_ready_web = bool(titles)
    sequences["S3_job_desc"] = {
        "ready": s3_ready_web,
        "web_extractable": True,  # best-effort via careers page
        "variables_resolved": (
            {"OPEN_ROLE": titles[0]} if s3_ready_web else {}
        ),
        "needs_enrichment": (
            ["FIRST_NAME", "COMPANY"] if s3_ready_web
            else ["FIRST_NAME", "COMPANY", "OPEN_ROLE (verify via LinkedIn/Apollo job posts)"]
        ),
        "evidence": {
            "checked_pages": careers.get("checked_pages", []) if careers else [],
            "matched_titles": titles,
        },
        "reason": (
            f"Found target title(s) on careers pages: {', '.join(titles)}"
            if s3_ready_web
            else "No matching titles found on careers pages; verify via Apollo/LinkedIn job-post search"
        ),
    }

    # S4 — HubSpot + headcount 100+
    sequences["S4_tier_upgrade_proxy"] = {
        "ready": False,
        "web_extractable": False,
        "variables_resolved": {},
        "needs_enrichment": ["FIRST_NAME", "COMPANY", "headcount>=100"],
        "reason": (
            "HubSpot detected — needs Apollo/Clearbit headcount >=100 to qualify"
            if has_hubspot
            else "HubSpot not detected on page; S4 does not apply"
        ),
        "hubspot_detected": has_hubspot,
    }

    # S5 — HubSpot + VP Sales/CRO contact
    sequences["S5_vp_reporting_pain"] = {
        "ready": False,
        "web_extractable": False,
        "variables_resolved": {},
        "needs_enrichment": ["FIRST_NAME", "COMPANY", "title_is_VP_Sales_or_CRO_or_Head_of_Revenue"],
        "reason": (
            "HubSpot detected — needs Apollo contact with VP Sales/CRO/Head of Revenue title"
            if has_hubspot
            else "HubSpot not detected on page; S5 does not apply"
        ),
        "hubspot_detected": has_hubspot,
    }

    # S6 — 2+ HubSpot artifacts
    artifact_count = len(hubspot_artifacts)
    s6_ready = artifact_count >= 2
    sequences["S6_multi_hub_complexity"] = {
        "ready": s6_ready,
        "web_extractable": True,
        "variables_resolved": {},
        "needs_enrichment": ["FIRST_NAME", "COMPANY"],
        "evidence": {
            "artifact_count": artifact_count,
            "artifacts": list(hubspot_artifacts.keys()),
        },
        "reason": (
            f"{artifact_count} HubSpot artifacts on page: {', '.join(hubspot_artifacts.keys())}"
            if s6_ready
            else f"Only {artifact_count} HubSpot artifact(s) detected; need 2+ for S6"
        ),
    }

    # S7 — HubSpot + headcount 51-1000 + industry (volume layer, no specific trigger)
    sequences["S7_compounding_mess"] = {
        "ready": False,
        "web_extractable": False,
        "variables_resolved": {},
        "needs_enrichment": ["FIRST_NAME", "COMPANY", "headcount_51_to_1000", "industry_in_target_list"],
        "reason": (
            "HubSpot detected — fallback sequence; needs Apollo headcount 51-1000 + target industry"
            if has_hubspot
            else "HubSpot not detected on page; S7 does not apply"
        ),
        "hubspot_detected": has_hubspot,
    }

    return sequences


def recommended_sequence(sequences):
    """Pick the most specific sequence that's ready, falling back to S7."""
    priority = [
        "S1_tech_stack_mismatch",
        "S6_multi_hub_complexity",
        "S3_job_desc",
        "S2_new_hire_90d",
        "S5_vp_reporting_pain",
        "S4_tier_upgrade_proxy",
        "S7_compounding_mess",
    ]
    for key in priority:
        if sequences.get(key, {}).get("ready"):
            return key
    # Nothing fully ready from web alone — surface the most useful next step
    if sequences["S7_compounding_mess"].get("hubspot_detected"):
        return "S7_compounding_mess"  # requires enrichment but applicable
    return None


# ---------- top-level orchestration ----------

def analyze(url, do_careers_scan=True):
    try:
        final_url, html = fetch_website(url)
    except urllib.error.URLError as e:
        return {"success": False, "url": url, "error": f"URL error: {e}", "error_type": "url_error"}
    except Exception as e:
        return {"success": False, "url": url, "error": str(e), "error_type": "fetch_error"}

    script_srcs, inline_scripts = extract_scripts(html)
    corpus = " ".join([html] + script_srcs + inline_scripts)

    hubspot_artifacts = detect_hubspot_artifacts(corpus)
    competing = detect_competing_stacks(corpus)

    careers = None
    if do_careers_scan:
        try:
            careers = scrape_careers_for_revops_roles(final_url, html)
        except Exception as e:
            careers = {"error": str(e), "checked_pages": [], "matched_titles": []}

    sequences = build_sequences(hubspot_artifacts, competing, careers)

    return {
        "success": True,
        "url": url,
        "resolved_url": final_url,
        "meta": extract_meta(html),
        "detection": {
            "hubspot": {
                "detected": bool(hubspot_artifacts),
                "artifact_count": len(hubspot_artifacts),
                "artifacts": hubspot_artifacts,
            },
            "competing_stacks": competing,
        },
        "sequences": sequences,
        "recommended_sequence": recommended_sequence(sequences),
        "diagnostics": {
            "html_length": len(html),
            "external_script_count": len(script_srcs),
            "inline_script_count": len(inline_scripts),
            "careers_scan": careers,
        },
        "analyzed_at": datetime.datetime.utcnow().isoformat() + "Z",
    }


# ---------- Vercel handler ----------

class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        url = params.get("url", [None])[0]
        # On serverless, default careers scan to OFF so a single function call
        # stays inside Vercel Hobby's 10s budget. Opt-in via ?careers=1.
        careers_param = params.get("careers", ["0"])[0]
        do_careers = careers_param in ("1", "true", "yes")

        if not url:
            wants_json = (
                params.get("format", [""])[0].lower() == "json"
                or "application/json" in (self.headers.get("Accept", "") or "").lower()
            )
            if wants_json:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "name": "TheRevOps detector",
                    "version": "1.0.0",
                    "usage": "/api/therevops?url=https://example.com",
                    "options": {
                        "careers": "set ?careers=1 to also scrape /careers and /jobs pages for HubSpot/RevOps job titles (slower)",
                    },
                    "sequences": [
                        "S1_tech_stack_mismatch", "S2_new_hire_90d", "S3_job_desc",
                        "S4_tier_upgrade_proxy", "S5_vp_reporting_pain",
                        "S6_multi_hub_complexity", "S7_compounding_mess",
                    ],
                }, indent=2).encode())
                return

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(LANDING_HTML.encode("utf-8"))
            return

        result = analyze(url, do_careers_scan=do_careers)
        self.send_response(200 if result.get("success") else 500)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(result, indent=2).encode())

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
