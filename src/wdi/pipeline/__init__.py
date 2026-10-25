"""The project pipeline on Dagster: versioned datasets in S3, shared history in Postgres.

See docs/pipeline-design.md for the decisions and docs/adding-a-stage.md for how to add a stage.

  settings.py    connection settings from the environment (.env)
  store.py       S3: version files, published copies of the official versions, local cache
  registry.py    Postgres: versions, which version each run used or made, official versions, promotions
  provenance.py  git: commit, dirty flag and diff of the code that made a version
  stages.py      Stage and Source declarations, turned into Dagster assets
  assets.py      the stages and sources of this project
  jobs.py        refresh, register, promote, compare, pull
  definitions.py the code locations prod and dev of the UI (prod.py, dev.py; dagster/workspace.yaml)
"""
