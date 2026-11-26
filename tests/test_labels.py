import json
import subprocess

import pytest

from wdi.identity_resolution import labels, probing


def pair(i: int, source="dblp", id_label=1, part="random") -> dict:
    shown = {"name": f"Ada {i}", "name_variants": [], "affiliation": None, "first_year": 2010, "last_year": 2020,
             "paper_count": 3, "shared_titles": 0, "titles": [], "links": [f"https://openalex.org/A{i}"]}
    return {"pair_id": f"{source}|t{i}|A{i}", "source": source, "openalex_id": f"A{i}", "source_id": f"t{i}",
            "split": "test", "id_label": id_label, "part": part, "strategy": None, "probes": [],
            "reason": "random match", "openalex": shown, "target": shown}


def write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


@pytest.fixture
def probing_files(tmp_path):
    return {probing.file("dblp"): write(tmp_path / probing.file("dblp"), [pair(i, id_label=i % 2) for i in range(6)]),
            probing.file("orcid"): write(tmp_path / probing.file("orcid"), [pair(9, "orcid")]),
            "probing.json": write(tmp_path / "probing.json", [])}


def answer(pair_id, label="same", evidence="records"):
    return {"pair_id": pair_id, "label": label, "evidence": evidence, "reason": "shared titles"}


def test_llm_labels_must_label_pairs_of_the_pool(tmp_path, probing_files):
    rows = [answer(f"dblp|t{i}|A{i}", "same" if i < 3 else "different") for i in range(4)] + [
        answer("orcid|t9|A9", "unsure", "web")]
    path = write(tmp_path / labels.LLM_FILE, rows)
    m = labels.validate_llm_labels({labels.LLM_FILE: path}, {"prod/probing": probing_files})["metrics"]
    assert (m["answers"], m["pool_pairs"], m["label.same"], m["evidence.web"], m["source.orcid"]) == (5, 7, 3, 1, 1)
    # iD labels of t0..t3: different same different same; the LLM agrees on t1 only (the unsure pair does not count)
    assert (m["id_agreement_pairs"], m["id_agreement"]) == (4, 0.25)
    for bad, error in ((answer("dblp|t99|A99"), "not a pair"), (answer("dblp|t1|A1", "maybe"), "label"),
                       (answer("dblp|t0|A0"), "twice"), ({**answer("dblp|t5|A5"), "evidence": None}, "evidence")):
        write(path, rows + [bad])
        with pytest.raises(ValueError, match=error):
            labels.validate_llm_labels({labels.LLM_FILE: path}, {"prod/probing": probing_files})


def test_label_checks_name_the_person_and_measure_the_llm(tmp_path, probing_files):
    llm = write(tmp_path / labels.LLM_FILE, [answer("dblp|t0|A0"), answer("dblp|t1|A1"), answer("dblp|t2|A2")])
    checks = [{"pair_id": "dblp|t0|A0", "label": "same", "labeller": "Leart"},
              {"pair_id": "dblp|t1|A1", "label": "different", "labeller": "Simon"},
              {"pair_id": "dblp|t1|A1", "label": "different", "labeller": "Leart"},
              {"pair_id": "dblp|t2|A2", "label": "unsure", "labeller": "Simon"}]
    path = write(tmp_path / labels.CHECKS_FILE, checks)
    inputs = {"prod/probing": probing_files, "prod/llm_labels": {labels.LLM_FILE: llm}}
    m = labels.validate_label_checks({labels.CHECKS_FILE: path}, inputs)["metrics"]
    assert (m["checks"], m["pairs"], m["labeller.Leart"], m["label.unsure"]) == (4, 3, 2, 1)
    assert (m["llm_agreement_pairs"], m["llm_agreement"]) == (2, 0.5)
    for bad, error in (({**checks[0]}, "twice"), ({**checks[0], "labeller": "Simon", "label": "no"}, "label"),
                       ({**checks[0], "labeller": " "}, "labeller")):
        write(path, checks + [bad])
        with pytest.raises(ValueError, match=error):
            labels.validate_label_checks({labels.CHECKS_FILE: path}, inputs)


def test_the_llm_reads_only_the_display_fields():
    text = labels.message([pair(1, id_label=0)])
    shown = json.loads(text.split("```json\n")[1].split("```")[0])
    assert set(shown[0]) == {"pair_id", "target_source", "openalex", "target"}
    for hidden in ("id_label", "split", "part", "probes", "random match"):
        assert hidden not in text
    cmd = labels.command("claude-opus-5-5", "medium")
    assert cmd[cmd.index("--tools") + 1] == "WebSearch,WebFetch" and "--strict-mcp-config" in cmd
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == labels.ANSWERS
    prompt = labels.PROMPT.read_text()
    assert "never decide by matching identifiers" in prompt.lower() and "do not use dois" in prompt.lower()


def test_labelling_appends_answers_and_continues_after_a_stop(tmp_path):
    pairs, out, calls = [pair(i) for i in range(5)], tmp_path / labels.LLM_FILE, []

    def run(batch, cmd, timeout):
        calls.append([p["pair_id"] for p in batch])
        if len(calls) == 3:
            return {"is_error": True, "result": "usage limit reached"}
        return {"structured_output": {"labels": [answer(p["pair_id"]) for p in batch if p["pair_id"] != "dblp|t1|A1"]
                                      + [answer("dblp|t99|A99")]}}

    assert labels.label(pairs, out, "m", "medium", batch_size=2, run=run, say=lambda m: None) == 3
    assert calls == [["dblp|t0|A0", "dblp|t1|A1"], ["dblp|t2|A2", "dblp|t3|A3"], ["dblp|t4|A4", "dblp|t1|A1"]]
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert [r["pair_id"] for r in rows] == ["dblp|t0|A0", "dblp|t2|A2", "dblp|t3|A3"]
    assert rows[0]["model"] == "m" and rows[0]["labelled_at"]
    log = [json.loads(line) for line in (tmp_path / "llm_labels.calls.jsonl").read_text().splitlines()]
    assert [c["answered"] for c in log] == [2, 3, 0] and log[2]["is_error"] and log[2]["result"] == "usage limit reached"
    calls.clear()
    assert labels.label(pairs, out, "m", "medium", batch_size=2, run=run, say=lambda m: None) == 1  # t4; t1 never
    assert calls == [["dblp|t1|A1", "dblp|t4|A4"], ["dblp|t1|A1"]] and labels.answered(out) == {f"dblp|t{i}|A{i}" for i in (0, 2, 3, 4)}


def test_labelling_waits_after_a_failed_call(tmp_path, monkeypatch):
    slept, results = [], iter([subprocess.TimeoutExpired("claude", 1), {"is_error": True, "result": "limit"},
                               {"structured_output": {"labels": [answer("dblp|t0|A0")]}}])

    def run(*args):
        if isinstance(result := next(results), Exception):
            raise result
        return result

    monkeypatch.setattr(labels.time, "sleep", slept.append)
    assert labels.label([pair(0)], tmp_path / "out.jsonl", "m", "medium", wait_minutes=30, run=run,
                        say=lambda m: None) == 1
    assert slept == [1800, 1800]


def test_the_llm_labels_only_pairs_without_an_id_label_in_a_fixed_random_order():
    pairs = [pair(i) for i in range(20)] + [{**pair(99), "label_by": "id"}]
    order = labels.to_label(pairs)
    assert len(order) == 20 and "dblp|t99|A99" not in {p["pair_id"] for p in order}
    assert order == labels.to_label(reversed(pairs)) and order != pairs[:20]


def test_people_check_a_random_sample_per_target_and_every_test_disagreement():
    rows = ([pair(i, id_label=1, part="corner") for i in range(10)] + [{**pair(i), "split": "train"} for i in range(10, 20)]
            + [pair(i, "orcid", id_label=0) for i in range(20, 30)])
    pairs = {r["pair_id"]: r for r in rows}
    llm = {p: "same" for p in pairs}
    llm.update({"dblp|t3|A3": "different", "dblp|t4|A4": "unsure", "dblp|t15|A15": "different",
                "orcid|t21|A21": "different"})
    del llm["dblp|t5|A5"]  # not answered: never checked
    chosen = labels.to_check(pairs, llm, per_target=2)
    ids = [r["pair_id"] for r in chosen]
    assert len(ids) == len(set(ids)) and "dblp|t5|A5" not in ids
    # every test pair the LLM and the iD disagree on (unsure too), not the train disagreement t15 unless sampled
    disagree = {"dblp|t3|A3", "dblp|t4|A4"} | {f"orcid|t{i}|A{i}" for i in range(20, 30) if i != 21}
    assert disagree <= set(ids)
    sampled = set(ids) - disagree
    assert len(sampled) <= 4 and all(p in llm for p in sampled)
    assert chosen == labels.to_check(dict(reversed(pairs.items())), llm, per_target=2)
    page = labels.page_pairs(chosen)
    assert page[0]["k"] == labels.page_key(ids[0]) and len(page[0]["k"]) == 12
    assert not {"id_label", "split", "part", "probes", "reason", "label"} & set(page[0])


def test_people_label_every_test_pair_nobody_checked_yet():
    rows = [pair(i) for i in range(10)] + [{**pair(i), "split": "train"} for i in range(10, 15)]
    pairs = {r["pair_id"]: r for r in rows}
    checked = {"dblp|t1|A1", "dblp|t2|A2", "dblp|t11|A11"}
    rest = labels.rest_of_test(pairs, checked)
    ids = [r["pair_id"] for r in rest]
    assert set(ids) == {f"dblp|t{i}|A{i}" for i in range(10)} - checked
    assert ids == [r["pair_id"] for r in labels.rest_of_test(dict(reversed(pairs.items())), checked)]
