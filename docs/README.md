# Project documentation

- [Contributing](../CONTRIBUTING.md)
- [Release notes](release-notes.md)
- [Lyrics providers](LYRICS_PROVIDERS.md)
- [AI Auto Sync setup and behavior](AI_SYNC.md)
- [Local AI validation](AI_VALIDATION.md)
- [AI performance and embedded-ground-truth benchmarks](AI_BENCHMARKS.md)
- [UI modernization results](UI_MODERNIZATION_RESULTS.md)
- [Multi-provider and Musixmatch notes](MULTI_PROVIDER_MUSIXMATCH.md)
- [Scanner/LRCLIB/AI benchmark summary](../benchmarks/RESULTS_SUMMARY.md)
- [Scanner and LRCLIB benchmark harness](../tools/perf/README.md)
- [AI synchronization benchmark harness](../tools/ai_sync_bench/README.md)

Generated per-run benchmark reports and obsolete provider investigations are
not kept in the repository. Use the harnesses to regenerate local reports.

The README screenshots in `docs/screenshots` come from the real application,
running on a generated demo library in a temporary directory. Recreate them on
a desktop session with `python tools/capture_screenshots.py`.
