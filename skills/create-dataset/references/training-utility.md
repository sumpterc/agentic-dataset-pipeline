# Training utility

## Begin with behavior

Describe what a trained model should do with the dataset. Examples include answering grounded questions, comparing entities, extracting structured facts, summarizing documents, classifying records, transforming inputs, or retrieving relevant passages. Define what it must not infer beyond evidence.

Create held-out canaries for the important behaviors and failure modes before synthesis. Keep their exact prompts and dedicated evidence out of training when leakage would invalidate the check.

## Choose representations deliberately

- Preserve raw records for future reprocessing.
- Create normalized records for consistent filtering and analysis.
- Create SFT only when an instruction/output relationship is supported.
- Use focused excerpts when full-record pairs have low information density.
- Include source/date qualifiers when facts are time-sensitive or disputed.
- Balance sources, entities, geographies, periods, and task types so volume from one easy source does not dominate usefulness.

## Audit usefulness

Measure at least source/type counts, eligible volume, missingness, duplicate clusters, split leakage, temporal coverage, geographic/entity coverage, record sizes, change/copy density where applicable, SFT recipe/task balance, and held-out evaluation inventory. Treat these as diagnostic evidence: do not weaken safety or rights gates to improve counts.

If the resulting data cannot support the intended behavior, report the gap and revise the source/design proposal. More rows are not a substitute for the right supervision.
