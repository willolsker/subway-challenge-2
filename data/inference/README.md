# Persistent inference artifacts

- `legacy/`: frozen results from the retired notes-only equipment worker and
  curated text-packet reviewer. Original prompt files, model configuration,
  active results, superseded records and curated response cache are retained
  byte-for-byte. These are unverified historical artifacts, not a work queue.
- `topology/`: configuration and content-addressed responses from the active
  geometry-aware topology resolver. Cache entries and archives require review;
  no entry establishes a graph transition. Failure receipts are local.

Pass `--resolution-cache data/inference/topology` to both the coverage compiler
and resolver to share persistent hypotheses across generated graph directories.
Pass `--legacy-inference data/inference/legacy` to the compiler only if the
historical equipment status is relevant to the analysis. It is read-only.

Generated graphs, packet lists and status indexes belong under `outputs/`.
