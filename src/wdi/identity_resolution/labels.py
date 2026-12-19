"""The labels of the labelling pool (CONTEXT.md: label), made outside the pipeline and registered as sources
(docs/adr/0002):

- llm_labels: an LLM labels the pool, label() below (auxiliary-datasets/labelling/label_pool.py runs it): headless Claude Code, one batch
  of pairs per call, every answer appended to llm_labels.jsonl. A pair already answered is skipped, so a restart
  after a usage limit continues where it stopped.
- label_checks: people check a sample of the LLM's labels on the labelling page; a person's answer wins.

Both are registered with the register_dataset job against the probing version whose pool they label (input
prod/probing); validate_llm_labels() and validate_label_checks() check them there.

The labeller reads only the display fields of the pool (probing.shown): never the iD label, the split or why the pair
was picked, and no DOIs. It is told to decide by works, affiliations and career, never by matching iDs.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from wdi.core.schema import read

LABELS = ("same", "different", "unsure")
EVIDENCE = ("records", "web")
LLM_FILE, CHECKS_FILE = "llm_labels.jsonl", "label_checks.jsonl"
PROMPT = Path(__file__).resolve().parents[3] / "auxiliary-datasets" / "labelling" / "label_prompt.md"
ANSWERS = {  # the JSON Schema of the LLM's answer to one batch (claude --json-schema)
    "type": "object", "additionalProperties": False, "required": ["labels"],
    "properties": {"labels": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["pair_id", "label", "evidence", "reason"],
        "properties": {"pair_id": {"type": "string"}, "label": {"enum": list(LABELS)},
                       "evidence": {"enum": list(EVIDENCE)}, "reason": {"type": "string"}}}}}}


# --- the pool and the registered labels -------------------------------------------------------------


def pool(paths) -> dict[str, dict]:
    """The pairs of labelling pool files (probing.file()), by pair_id."""
    return {r["pair_id"]: r for path in paths for r in read(Path(path))}


def to_label(pairs, seed: int = 42) -> list[dict]:
    """The pairs the LLM labels (not those that keep their iD label, label_by "id"), in a random but fixed order, so a
    batch mixes targets, parts and iD labels."""
    def key(r: dict) -> str:
        return hashlib.sha1(f"{seed}|{r['pair_id']}".encode()).hexdigest()

    return sorted((r for r in pairs if r.get("label_by", "llm") == "llm"), key=key)


def pool_of(files: dict[str, Path]) -> dict[str, dict]:
    """The pool of a probing version from its files ({name: path})."""
    return pool(p for name, p in sorted(files.items()) if name.endswith("_labelling_pool.jsonl"))


def answered(path: Path) -> set[str]:
    """The pair_ids that have an answer in a labels file (none if it does not exist)."""
    return {r["pair_id"] for r in read(path)} if path.exists() else set()


def check_rows(rows: list[dict], pairs: dict[str, dict], key) -> None:
    """Raise ValueError unless every row labels a pair of the pool, once per key, with a known label."""
    seen = set()
    for i, r in enumerate(rows, 1):
        if r.get("pair_id") not in pairs:
            raise ValueError(f"line {i}: {r.get('pair_id')!r} is not a pair of the labelling pool")
        if r.get("label") not in LABELS:
            raise ValueError(f"line {i}: label {r.get('label')!r} is none of {', '.join(LABELS)}")
        if key(r) in seen:
            raise ValueError(f"line {i}: {key(r)} is labelled twice")
        seen.add(key(r))


def agreement(labels: dict[str, str], other: dict[str, str]) -> dict:
    """How often two labellings of the same pairs agree, on the pairs both call same or different."""
    both = [p for p in labels.keys() & other.keys() if labels[p] != "unsure" and other[p] != "unsure"]
    agree = sum(labels[p] == other[p] for p in both)
    return {"pairs": len(both), "agree": agree, "rate": round(agree / len(both), 4) if both else None}


def id_labels(pairs: dict[str, dict]) -> dict[str, str]:
    return {p: "same" if r["id_label"] else "different" for p, r in pairs.items()}


def validate_llm_labels(paths: dict[str, Path], inputs: dict[str, dict[str, Path]]) -> dict:
    """register_dataset of llm_labels: every answer labels a pair of the pool of the probing version it names, once,
    with a label, its evidence and a reason. Metrics: the answers per label, evidence, target and part, and how often
    they agree with the iD label (the second opinion)."""
    pairs = pool_of(inputs["prod/probing"])
    rows = list(read(paths[LLM_FILE]))
    check_rows(rows, pairs, lambda r: r["pair_id"])
    for i, r in enumerate(rows, 1):
        if r.get("evidence") not in EVIDENCE or not isinstance(r.get("reason"), str):
            raise ValueError(f"line {i}: needs evidence ({', '.join(EVIDENCE)}) and a reason")
    count = lambda f: dict(Counter(map(f, rows)))
    llm = {r["pair_id"]: r["label"] for r in rows}
    with_id = agreement(llm, id_labels(pairs))
    return {"metrics": {"answers": len(rows), "pool_pairs": len(pairs),
                        **{f"label.{k}": n for k, n in count(lambda r: r["label"]).items()},
                        **{f"evidence.{k}": n for k, n in count(lambda r: r["evidence"]).items()},
                        **{f"source.{k}": n for k, n in count(lambda r: pairs[r["pair_id"]]["source"]).items()},
                        **{f"part.{k}": n for k, n in count(lambda r: pairs[r["pair_id"]]["part"]).items()},
                        "id_agreement": with_id["rate"], "id_agreement_pairs": with_id["pairs"]}}


def validate_label_checks(paths: dict[str, Path], inputs: dict[str, dict[str, Path]]) -> dict:
    """register_dataset of label_checks: every check labels a pair of the pool, once per person, and names who
    checked it. Metrics: the checks per person and label, and how often the LLM agrees with the people."""
    pairs = pool_of(inputs["prod/probing"])
    rows = list(read(paths[CHECKS_FILE]))
    check_rows(rows, pairs, lambda r: (r["pair_id"], r.get("labeller")))
    if missing := [i for i, r in enumerate(rows, 1) if not str(r.get("labeller") or "").strip()]:
        raise ValueError(f"lines {missing[:5]}: no labeller")
    llm = {r["pair_id"]: r["label"] for r in read(inputs["prod/llm_labels"][LLM_FILE])}
    people = {r["pair_id"]: r["label"] for r in rows}
    with_llm = agreement(llm, people)
    return {"metrics": {"checks": len(rows), "pairs": len(people),
                        **{f"labeller.{k}": n for k, n in Counter(r["labeller"] for r in rows).items()},
                        **{f"label.{k}": n for k, n in Counter(r["label"] for r in rows).items()},
                        "llm_agreement": with_llm["rate"], "llm_agreement_pairs": with_llm["pairs"]}}


# --- the pairs people check (the labelling page) ----------------------------------------------------


def page_key(pair_id: str) -> str:
    """The short key of a pair on the labelling page and in its database (a pair_id has / and |)."""
    return hashlib.sha1(pair_id.encode()).hexdigest()[:12]


def to_check(pairs: dict[str, dict], llm: dict[str, str], per_target: int = 100, seed: int = 42) -> list[dict]:
    """The pairs people check on the labelling page: per target, per_target random pairs of all the LLM labelled (they
    measure its accuracy), and every test pair whose LLM label is not its iD label, unsure included (a person's answer
    decides those test labels). Each pair once, in a random but fixed order, so the page mixes both kinds."""
    def key(pair_id: str, what: str) -> str:
        return hashlib.sha1(f"{seed}|{what}|{pair_id}".encode()).hexdigest()

    by_id = id_labels(pairs)
    chosen = {p for p in pairs if pairs[p]["split"] == "test" and p in llm and llm[p] != by_id[p]}
    for source in sorted({r["source"] for r in pairs.values()}):
        labelled = sorted((p for p in llm if p in pairs and pairs[p]["source"] == source), key=lambda p: key(p, "sample"))
        chosen.update(labelled[:per_target])
    return [pairs[p] for p in sorted(chosen, key=lambda p: key(p, "order"))]



def rest_of_test(pairs: dict[str, dict], checked: set[str], seed: int = 42) -> list[dict]:
    """The test pairs no person has checked yet (checked: the pair_ids of label_checks), so that people label the
    whole test set by hand. In a random but fixed order, so each labeller's block mixes targets and parts."""
    rest = [p for p, r in pairs.items() if r["split"] == "test" and p not in checked]
    order = lambda p: hashlib.sha1(f"{seed}|order|{p}".encode()).hexdigest()
    return [pairs[p] for p in sorted(rest, key=order)]

def page_pairs(pairs: list[dict]) -> list[dict]:
    """The labelling page's data: per pair its key, its pair_id (to write label_checks) and the display fields the LLM
    read (shown). Not the iD label, the split, the part or the LLM's answer: the people check blind."""
    return [{"k": page_key(p["pair_id"]), **shown(p)} for p in pairs]


# --- labelling by the LLM ---------------------------------------------------------------------------


def shown(pair: dict) -> dict:
    """What the LLM reads of a pair: its pair_id and the display fields of both records, nothing else."""
    return {"pair_id": pair["pair_id"], "target_source": pair["source"], "openalex": pair["openalex"],
            "target": pair["target"]}


def message(batch: list[dict]) -> str:
    return (f"Label these {len(batch)} pairs. Answer with exactly one label per pair_id.\n\n```json\n"
            + json.dumps([shown(p) for p in batch], ensure_ascii=False, indent=1) + "\n```\n")


def command(model: str, effort: str, prompt: Path = PROMPT) -> list[str]:
    """Headless Claude Code with only web search and fetch, no MCP servers, no CLAUDE.md, hooks or plugins, the
    labelling prompt as its system prompt, and the answer as JSON that matches ANSWERS."""
    return ["claude", "-p", "--model", model, "--effort", effort,
            "--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch,WebFetch", "--permission-prompts", "none",
            "--strict-mcp-config", "--safe-mode", "--disable-slash-commands", "--no-session-persistence",
            "--system-prompt-file", str(prompt), "--output-format", "json", "--json-schema", json.dumps(ANSWERS)]


def ask(batch: list[dict], cmd: list[str], timeout: int) -> dict:
    """The JSON result of one call of claude on a batch, from an empty directory (no project files to read)."""
    with tempfile.TemporaryDirectory(prefix="label-pool-") as empty:
        done = subprocess.run(cmd, input=message(batch), capture_output=True, text=True, cwd=empty, timeout=timeout)
    try:
        result = json.loads(done.stdout)
    except json.JSONDecodeError:
        result = {"is_error": True, "result": (done.stdout or done.stderr).strip()[-2000:]}
    return {**result, "returncode": done.returncode}


def answers(result: dict, batch: list[dict]) -> list[dict]:
    """The valid answers of a result: one per pair of the batch at most, with a label and evidence of LABELS and
    EVIDENCE. Pairs without a valid answer stay unanswered (a later batch asks again)."""
    asked, out = {p["pair_id"] for p in batch}, {}
    for a in (result.get("structured_output") or {}).get("labels", []):
        if (a.get("pair_id") in asked and a["pair_id"] not in out and a.get("label") in LABELS
                and a.get("evidence") in EVIDENCE):
            out[a["pair_id"]] = {k: a[k] for k in ("pair_id", "label", "evidence", "reason")}
    return list(out.values())


def log_call(path: Path, batch: list[dict], result: dict, seconds: float) -> None:
    """One line per call of claude in path: when, which pairs, how it went (turns, time, the models that answered)."""
    row = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "pairs": [p["pair_id"] for p in batch],
           "seconds": round(seconds), "is_error": bool(result.get("is_error")),
           "answered": len((result.get("structured_output") or {}).get("labels", [])),
           **{k: result.get(k) for k in ("num_turns", "duration_ms", "total_cost_usd", "session_id")},
           "models": sorted(result.get("modelUsage") or {}),
           "result": str(result.get("result"))[:500] if result.get("is_error") else None}
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def label(pairs: list[dict], out: Path, model: str, effort: str, batch_size: int = 10, wait_minutes: float = 0,
          max_failures: int = 48, timeout: int = 1800, run=ask,
          say=lambda m: print(m, file=sys.stderr, flush=True)) -> int:
    """Label the pairs of the pool that out does not answer yet, batch by batch; every answer is appended to out at
    once (with model, effort and time), every call to <out>.calls.jsonl (log_call). A pair the answer leaves out is
    asked once more at the end. A failed call (a usage limit, a timeout) is tried again after wait_minutes, at most
    max_failures times in a row, or ends the run (wait_minutes 0); a restart continues. Returns the number of new
    answers."""
    todo = [p for p in pairs if p["pair_id"] not in answered(out)]
    say(f"{len(todo)} pairs to label, {len(pairs) - len(todo)} answered already")
    cmd, new, failures, calls, asked = command(model, effort), 0, 0, 0, Counter()
    while todo:
        batch, rest = todo[:batch_size], todo[batch_size:]
        started = time.time()
        try:
            result = run(batch, cmd, timeout)
        except subprocess.TimeoutExpired:
            result = {"is_error": True, "result": f"no answer within {timeout} s"}
        log_call(out.with_name(out.stem + ".calls.jsonl"), batch, result, time.time() - started)
        if result.get("is_error") or "structured_output" not in result:
            failures += 1
            say(f"call failed: {str(result.get('result'))[:300]}")
            if not wait_minutes or failures >= max_failures:
                return new
            say(f"waiting {wait_minutes} minutes (failure {failures} of at most {max_failures})")
            time.sleep(wait_minutes * 60)
            continue
        failures, calls, got = 0, calls + 1, answers(result, batch)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with open(out, "a", encoding="utf-8") as f:
            f.writelines(json.dumps({**a, "model": model, "effort": effort, "labelled_at": stamp}, ensure_ascii=False)
                         + "\n" for a in got)
            f.flush()
            os.fsync(f.fileno())
        new += len(got)
        done = {a["pair_id"] for a in got}
        asked.update(p["pair_id"] for p in batch)
        todo = rest + [p for p in batch if p["pair_id"] not in done and asked[p["pair_id"]] < 2]
        say(f"call {calls}: {len(got)}/{len(batch)} answered in {time.time() - started:.0f} s "
            f"({dict(Counter(a['label'] for a in got))}, {result.get('num_turns')} turns); {new} new, "
            f"{len(todo)} to go")
    return new
