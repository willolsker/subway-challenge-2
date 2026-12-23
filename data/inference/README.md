# Persistent inference artifacts

- `benchmark/pilot/` contains the six unverified, independent JSON graph proposals
  used by the [blind station benchmark](../../station_benchmark/README.md).
  The coverage compiler and solver do not import them.

- `legacy/`: frozen results from the retired notes-only equipment worker and
  curated text-packet reviewer. Original prompt files, model configuration,
  active results, superseded records and curated response cache are retained
  byte-for-byte. These are unverified historical artifacts, not a work queue.
- `topology/`: configuration and content-addressed responses from the active
  K3.1-Pro Thinking worker. Each validated response covers one complex. Cache entries and archives require review;
  no entry establishes a graph transition. Failure receipts are local.

Pass `--resolution-cache data/inference/topology` to both the coverage compiler
and resolver to share persistent hypotheses across generated graph directories.
Pass `--legacy-inference data/inference/legacy` to the compiler only if the
historical equipment status is relevant to the analysis. It is read-only.

Generated graphs, packet lists and status indexes belong under `outputs/`.
