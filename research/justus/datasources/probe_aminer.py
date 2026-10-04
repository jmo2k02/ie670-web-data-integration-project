"""Probe AMiner / Open Academic Graph (OAG) as a source of AI-researcher records.

Checks four things, all without an account:
  1. AMiner Open Platform API (datacenter.aminer.cn): lists the scholar endpoints, their
     documented fields and prices, and tries one call without a token.
     Set AMINER_API_TOKEN in .env to also call person/search + person/detail for a few seeds.
  2. OAG v3.3 person dump (opendata.aminer.cn/dataset/v6_oag_author.zip, 1.2 GB):
     streamed over HTTP and inflated on the fly, nothing is written to disk. By default only
     the first SAMPLE_MB megabytes are read (a sample); with --full the whole dump is streamed
     (~20 min at ~1 MB/s) to count persons and to match names against the S2 sample.
  3. AMiner "Academic Social Network" author file (AMiner-Author.zip, 175 MB, ~2014):
     streamed the same way; it has research interests, so AI researchers can be selected.
  4. "AI 2000 Scholars" (2023, 2,000 people, 57 KB): downloaded and parsed.

Writes output/aminer/summary.json plus small raw samples.

    uv run probe_aminer.py           # sample of the OAG dump (fast)
    uv run probe_aminer.py --full    # stream the full OAG person dump (~1.2 GB, not stored)
"""

import io
import json
import os
import re
import struct
import sys
import time
import unicodedata
import zipfile
import zlib
from collections import Counter, defaultdict
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")  # real environment variables win over .env

OUT = Path(__file__).parent / "output" / "aminer"
S2_SAMPLE = Path(__file__).parent / "output" / "semantic_scholar" / "venue_author_sample.json"
HUB = "https://open.aminer.cn/hub"
GATEWAY = "https://datacenter.aminer.cn/gateway/open_platform/api"
OAG_AUTHOR = "https://opendata.aminer.cn/dataset/v6_oag_author.zip"
OAG_FILES = ["v6_oag_author.zip", "v6_oag_org.zip", "v6_oag_venue.zip"] + [
    f"v6_oag_publication_{i}.zip" for i in range(1, 18)]
AMINER_AUTHOR_2014 = "https://lfs.aminer.cn/lab-datasets/aminerdataset/AMiner-Author.zip"
AI2000 = "https://originalfileserver.aminer.cn/sys/aminer/ai10/report/2022/AI_2000_Scholars_in_2023.zip"
SAMPLE_MB = 8
TOKEN = os.environ.get("AMINER_API_TOKEN")
SCHOLAR_API_IDS = {  # ids from HUB/openapi/list
    "person/search": "671a19a46e728a29db292f73",
    "person/detail": "650c01ada35ad00c78dbb65f",
    "person/figure": "650c0336a35ad00c78dbb661",
    "person/stat": "6a0c0a120dd5607f8c302465",
    "person/paper": "652252e007bac596e60d91da",
}
# Keywords used to flag an author of the 2014 dump as an AI researcher via #t (interests).
AI_TERMS = re.compile(
    r"\b(machine learning|neural network|deep learning|reinforcement learning|artificial intelligence|"
    r"computer vision|natural language|support vector|bayesian network|knowledge representation|"
    r"pattern recognition|image classification|speech recognition|kernel method|graphical model|"
    r"multi-agent|planning|semi-supervised|unsupervised|classifier|feature selection|"
    r"active learning|transfer learning|topic model|clustering)\b", re.I)

status_log: Counter = Counter()
SESSION = requests.Session()
SESSION.mount("https://", requests.adapters.HTTPAdapter(
    max_retries=requests.adapters.Retry(total=5, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504),
                                        allowed_methods=("GET", "HEAD"))))


def norm_name(s: str | None) -> str:
    """Lowercase, strip accents and punctuation, collapse spaces."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z ]", " ", s.lower().replace("-", " "))
    return re.sub(r"\s+", " ", s).strip()


def filled(v) -> bool:
    return v not in (None, "", [], {})


def stream_zip_member(url: str, max_bytes: int | None = None):
    """Yield decompressed text lines of the FIRST member of a remote zip, streaming over HTTP.

    Relies on the local file header at offset 0 (true for both AMiner zips). Stops after
    max_bytes compressed bytes if given. Nothing is written to disk.
    """
    headers = {"Range": f"bytes=0-{max_bytes - 1}"} if max_bytes else {}
    with SESSION.get(url, headers=headers, stream=True, timeout=120) as r:
        status_log[r.status_code] += 1
        r.raise_for_status()
        it = r.iter_content(1 << 20)
        buf = b""
        while len(buf) < 30:
            buf += next(it)
        sig, _, flag, method, _, _, _, csize, usize, fl, el = struct.unpack("<IHHHHHIIIHH", buf[:30])
        assert sig == 0x04034B50 and method == 8, "unexpected zip layout"
        while len(buf) < 30 + fl + el:
            buf += next(it)
        yield {"member": buf[30:30 + fl].decode(), "compressed": csize, "uncompressed": usize}
        dec = zlib.decompressobj(-15)
        rest, data = "", buf[30 + fl + el:]
        while True:
            text = rest + dec.decompress(data).decode("utf-8", "replace")
            lines = text.split("\n")
            rest = lines.pop()
            yield from lines
            if dec.eof:
                break
            try:
                data = next(it)
            except StopIteration:
                break
        if rest:
            yield rest


def probe_open_platform() -> dict:
    apis = SESSION.get(f"{HUB}/openapi/list", timeout=30).json()["data"]
    status_log[200] += 1
    docs = {}
    for name, doc_id in SCHOLAR_API_IDS.items():
        d = SESSION.get(f"{HUB}/openapi/doc", params={"id": doc_id}, timeout=30).json()["data"]
        docs[name] = {"url": d["url_online"], "method": d["method"], "price_cny_per_call": d["price"],
                      "params": [p["name"] for p in d["param"]],
                      "response_fields": [f["name"] for f in d["response_fields"]]}
        time.sleep(0.3)
    r = requests.post(f"{GATEWAY}/person/search", json={"name": "Yoshua Bengio", "size": 10},
                      headers={"Content-Type": "application/json;charset=utf-8",
                               **({"Authorization": TOKEN} if TOKEN else {})}, timeout=30)
    status_log[r.status_code] += 1
    return {
        "n_apis_listed": len(apis),
        "all_apis": [{"title": a["title"], "price_cny": a["price"], "method": a["method"]} for a in apis],
        "scholar_endpoints": docs,
        "person_search_test": {"token_used": bool(TOKEN), "http_status": r.status_code, "body": r.text[:300]},
    }


def oag_file_sizes() -> dict:
    sizes = {}
    for f in OAG_FILES:
        h = SESSION.head(f"https://opendata.aminer.cn/dataset/{f}", timeout=30)
        status_log[h.status_code] += 1
        time.sleep(0.3)
        sizes[f] = {"status": h.status_code, "bytes": int(h.headers.get("Content-Length", 0)),
                    "last_modified": h.headers.get("Last-Modified")}
    return sizes


def load_s2() -> tuple[list[dict], dict[str, list[dict]]]:
    s2 = json.loads(S2_SAMPLE.read_text())
    by_name = defaultdict(list)
    for a in s2:
        by_name[norm_name(a.get("name"))].append(a)
    return s2, by_name


def probe_oag_persons(full: bool, s2_names: dict) -> tuple[dict, list[dict]]:
    gen = stream_zip_member(OAG_AUTHOR, None if full else SAMPLE_MB << 20)
    meta = next(gen)
    n, n_bad, fill, sample = 0, 0, Counter(), []
    matches = defaultdict(list)   # s2 normalised name -> OAG persons with that name
    t0 = time.time()
    for line in gen:
        line = line.strip()
        if not line:
            continue
        try:
            p = json.loads(line)
        except json.JSONDecodeError:
            n_bad += 1   # last, truncated line of a partial read
            continue
        n += 1
        for k, v in p.items():
            fill[k] += filled(v)
        if len(sample) < 500:
            sample.append(p)
        key = norm_name(p.get("name"))
        if key in s2_names:
            matches[key].append({"id": p.get("id"), "org": p.get("org")})
        if full and n % 2_000_000 == 0:
            print(f"  OAG persons streamed: {n:,} ({time.time() - t0:.0f}s)", flush=True)
    return {
        "member": meta,
        "mode": "full stream" if full else f"first {SAMPLE_MB} MB compressed",
        "records_read": n,
        "unparsable_lines": n_bad,
        "fields_seen": sorted(fill),
        "fill_rate": {k: round(v / n, 3) for k, v in fill.items()},
        "matches": matches,
    }, sample


def probe_aminer_2014(s2_names: dict) -> tuple[dict, list[dict]]:
    gen = stream_zip_member(AMINER_AUTHOR_2014)
    meta = next(gen)
    tags = {"#index": "index", "#n": "name", "#a": "affiliations", "#pc": "paper_count",
            "#cn": "citation_count", "#hi": "h_index", "#pi": "p_index", "#upi": "up_index",
            "#t": "interests"}
    rec, n, fill, ai_fill, n_ai, sample, ai_sample = {}, 0, Counter(), Counter(), 0, [], []
    name_hits_all, name_hits_ai = set(), set()
    matches = defaultdict(list)

    def flush(r):
        nonlocal n, n_ai
        if not r:
            return
        n += 1
        for k in tags.values():
            fill[k] += filled(r.get(k))
        is_ai = bool(AI_TERMS.search(r.get("interests", "")))
        key = norm_name(r.get("name"))
        if key in s2_names:
            name_hits_all.add(key)
            matches[key].append({"id": r.get("index"), "org": r.get("affiliations")})
            if is_ai:
                name_hits_ai.add(key)
        if is_ai:
            n_ai += 1
            for k in tags.values():
                ai_fill[k] += filled(r.get(k))
            if len(ai_sample) < 300:
                ai_sample.append(r)
        if len(sample) < 200:
            sample.append(r)

    for line in gen:
        line = line.rstrip("\r")
        if line.startswith("#index"):
            flush(rec)
            rec = {}
        for t, k in tags.items():
            if line.startswith(t + " ") or line == t:
                rec[k] = line[len(t):].strip()
                break
    flush(rec)
    return {
        "member": meta,
        "records": n,
        "fill_rate": {k: round(v / n, 3) for k, v in fill.items()},
        "ai_selected_by_interest_keywords": n_ai,
        "ai_fill_rate": {k: round(v / max(n_ai, 1), 3) for k, v in ai_fill.items()},
        "s2_names_matched_any": len(name_hits_all),
        "s2_names_matched_ai_subset": len(name_hits_ai),
        "matches": matches,
    }, sample + ai_sample


def probe_ai2000(s2_names: dict) -> tuple[dict, list[dict]]:
    r = SESSION.get(AI2000, timeout=60)
    status_log[r.status_code] += 1
    z = zipfile.ZipFile(io.BytesIO(r.content))
    data = json.loads(z.read(z.namelist()[0]))
    fields = {"name.en": lambda d: d["name"].get("en"), "name.zh": lambda d: d["name"].get("zh"),
              "domain.en": lambda d: d["domain"].get("en"), "rank": lambda d: d.get("rank"),
              "gener (sic, gender)": lambda d: d.get("gener"), "org.en": lambda d: d["org"].get("en"),
              "employer_type": lambda d: d.get("employer_type"), "region.en": lambda d: d["region"].get("en")}
    names = {norm_name(d["name"]["en"]) for d in data}
    s2_hits = sorted(k for k in s2_names if k in names)
    return {
        "records": len(data),
        "distinct_names": len(names),
        "keys_seen": sorted({k for d in data for k in d}),
        "fill_rate": {f: round(sum(filled(g(d)) for d in data) / len(data), 3) for f, g in fields.items()},
        "domains": Counter(d["domain"]["en"] for d in data).most_common(),
        "s2_names_matched": len(s2_hits),
        "s2_names_matched_examples": s2_hits[:20],
    }, data[:100]


def overlap_report(s2: list[dict], matches: dict) -> dict:
    """Name matches of S2 sample authors in OAG, plus a check whether any candidate shares an org token."""
    n_matched = sum(1 for a in s2 if norm_name(a.get("name")) in matches)
    cands = [len(v) for v in matches.values()]
    with_aff = [a for a in s2 if a.get("affiliations")]
    org_conf = 0
    for a in with_aff:
        cs = matches.get(norm_name(a.get("name")), [])
        toks = {t for aff in a["affiliations"] for t in norm_name(aff).split() if len(t) > 3}
        if any(toks & set(norm_name(c.get("org")).split()) for c in cs):
            org_conf += 1
    return {
        "method": "exact normalised full-name match (lowercase, accents/punctuation removed); no shared IDs (OAG person dump has no DBLP/ORCID)",
        "s2_sample_size": len(s2),
        "s2_authors_with_name_match": n_matched,
        "candidates_per_matched_name": {"median": sorted(cands)[len(cands) // 2] if cands else None,
                                        "max": max(cands) if cands else None},
        "s2_authors_with_affiliation": len(with_aff),
        "of_those_name_match_and_org_token_overlap": org_conf,
    }


def main() -> None:
    full = "--full" in sys.argv
    OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    s2, s2_names = load_s2()

    platform = probe_open_platform()
    sizes = oag_file_sizes()
    print("open platform + OAG sizes done", flush=True)
    oag, oag_sample = probe_oag_persons(full, s2_names)
    print(f"OAG persons: {oag['records_read']:,} read", flush=True)
    a14, a14_sample = probe_aminer_2014(s2_names)
    print(f"AMiner-Author 2014: {a14['records']:,} records", flush=True)
    ai2k, ai2k_sample = probe_ai2000(s2_names)

    (OUT / "oag_v3_3_person_sample.json").write_text(json.dumps(oag_sample, indent=1, ensure_ascii=False))
    (OUT / "aminer_author_2014_sample.json").write_text(json.dumps(a14_sample, indent=1, ensure_ascii=False))
    (OUT / "ai2000_sample.json").write_text(json.dumps(ai2k_sample, indent=1, ensure_ascii=False))

    matches = oag.pop("matches")
    a14["overlap_with_s2"] = overlap_report(s2, a14.pop("matches"))
    summary = {
        "date": time.strftime("%Y-%m-%d"),
        "open_platform_api": platform,
        "oag_v3_3_files": sizes,
        "oag_v3_3_total_download_gb": round(sum(v["bytes"] for v in sizes.values()) / 1e9, 1),
        "oag_v3_3_persons": oag,
        "oag_v3_3_overlap_with_s2": overlap_report(s2, matches) if full else
            "run with --full; a partial read is not meaningful for overlap",
        "aminer_author_2014": a14,
        "ai2000_scholars_2023": ai2k,
        "http_status_counts": dict(status_log),
        "runtime_seconds": round(time.time() - t0, 1),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps({k: v for k, v in summary.items() if k != "open_platform_api"}, indent=2, ensure_ascii=False)[:6000])


if __name__ == "__main__":
    main()
