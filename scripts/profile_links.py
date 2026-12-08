"""Resolve person identifiers with cached upstream rules.

The registry matches identifiers in person records to schemes such as the
Scholar author ID. Refresh it with `python scripts/profile_links.py` when
adding a rule or a WebFinger account. Site builds read the cache offline.
"""

import json
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

CACHE = Path(__file__).with_name("profile_link_rules.json")
PROFILE_RULES = json.loads(CACHE.read_text())
PROFILE_PAGE = "http://webfinger.net/rel/profile-page"


def account_hosts():
    """Hosts whose account links are represented by resolved identifiers."""
    urls = (url for rule in PROFILE_RULES for url in (
        [rule["formatter"]] if "formatter" in rule
        else [item["url"] for item in rule["webfinger"]]
    ))
    return {urlsplit(url).hostname.removeprefix("www.") for url in urls}


def profile_links(record):
    """Yield CSS class, display label and URL for supported profile schemes."""
    for rule in PROFILE_RULES:
        creators = {rule["creator"], *rule.get("creator_aliases", ())}
        for ident in record.get("identifiers") or ():
            creator = ident.get("creator")
            if isinstance(creator, dict):
                creator = creator.get("pid")
            if (not isinstance(creator, str) or creator not in creators
                    or ident.get("schema_type") != rule["schema_type"]):
                continue
            notation = ident.get("notation")
            if not isinstance(notation, str) or not notation:
                continue
            if "formatter" in rule:
                url = rule["formatter"].replace("$1", quote(notation, safe=""))
            else:
                discovered = rule["webfinger"]
                url = next((item["url"] for item in discovered if item["notation"] == notation), None)
                if url is None and https_url(notation):
                    host = urlsplit(notation).hostname
                    if any(urlsplit(item["notation"]).hostname == host for item in discovered):
                        url = notation
            if url:
                yield rule["css_class"], rule["label"], url


def read_json(url):
    request = Request(url, headers={
        "Accept": "application/json", "User-Agent": "CON-profile-links (centerforopenneuroscience.org)",
    })
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def https_url(value):
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None


def wikidata_formatter(entity):
    claims = entity["claims"]["P1630"]
    for rank in ("preferred", "normal"):
        values = {claim["mainsnak"].get("datavalue", {}).get("value")
                  for claim in claims if claim["rank"] == rank}
        templates = {value for value in values if https_url(value) and value.count("$1") == 1}
        if len(templates) == 1:
            return templates.pop()
        if templates:
            raise ValueError("More than one formatter URL at the same Wikidata rank")
    raise ValueError("No HTTPS formatter URL with one identifier placeholder")


def webfinger_profile(resource):
    _, sep, host = resource.rpartition("@")
    if not sep or not resource.startswith("acct:") or urlsplit(f"https://{host}").hostname != host:
        raise ValueError(f"Expected a WebFinger account, received {resource!r}")
    query = urlencode({"resource": resource})
    document = read_json(f"https://{host}/.well-known/webfinger?{query}")
    return next(link["href"] for link in document["links"]
                if link["rel"] == PROFILE_PAGE and https_url(link.get("href")))


def refresh():
    for rule in PROFILE_RULES:
        if "wikidata_property" in rule:
            prop = rule["wikidata_property"]
            entity = read_json(f"https://www.wikidata.org/wiki/Special:EntityData/{prop}.json")["entities"][prop]
            rule["formatter"] = wikidata_formatter(entity)
            rule["source_revision"] = entity["lastrevid"]
        else:
            for profile in rule["webfinger"]:
                profile["url"] = webfinger_profile(profile["resource"])
    CACHE.write_text(json.dumps(PROFILE_RULES, indent=2) + "\n")


if __name__ == "__main__":
    refresh()
