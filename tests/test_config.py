import importlib

import yaml

from wdi import ROOT, config


def test_sections_missing_from_config_yaml_come_from_the_template(tmp_path, monkeypatch):
    template = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
    old = {"dblp": {**template["dblp"], "changed": True}, "openalex": template["openalex"],
           "overlap": template["overlap"]}
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(old), encoding="utf-8")
    monkeypatch.setenv("WDI_CONFIG", str(tmp_path / "config.yaml"))
    try:
        importlib.reload(config)
        assert config.DBLP["changed"] is True
        assert set(config.CONFIG) == set(template) and config.CONFIG["gold_standard"] == template["gold_standard"]
    finally:
        monkeypatch.undo()
        importlib.reload(config)
