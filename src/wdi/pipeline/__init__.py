"""The project pipeline on Dagster: versioned datasets in S3, shared history in Postgres.

See docs/pipeline-design.md for the decisions and docs/adding-a-stage.md for how to add a stage.

  store.py       S3: version files, published copies of the official versions, local cache
  registry.py    Postgres: versions, which version each run used or made, official versions, promotions
  provenance.py  git: commit, dirty flag and diff of the code that made a version
  stages.py      Stage and Source declarations, AST code fingerprinting, Dagster asset wrappers
  assets/        the sources, stages, and dev samples organized by pipeline step
  jobs/          refresh, register, promote, compare, pull, and record-preview maintenance jobs
  definitions.py the code locations prod and dev of the UI (prod.py, dev.py; dagster/workspace.yaml)
"""
