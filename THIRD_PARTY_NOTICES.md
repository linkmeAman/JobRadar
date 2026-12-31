# Third-party notices

Job Radar's own code and documents are under the [AGPL-3.0](LICENSE). The files
below contain other people's data. They are separate works that keep their own
licences; the AGPL does not cover them.

| File | Source | Licence | Changes |
|---|---|---|---|
| `job_radar/sources/ats_boards.json` | [job-board-aggregator](https://github.com/Riley-Dorrington/job-board-aggregator) datasets | [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/), **non-commercial use only** | Selected boards, reformatted |
| Company names in the same file, and `job_radar/sources/ats_directory.json` | [StoreSignal ATS job boards directory](https://github.com/storesignalhq/ats-job-boards) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Selected boards, reformatted |

For commercial use, replace `ats_boards.json` with a list you may use, or with an
empty list (`[]`). Job Radar then uses the boards in `ats_companies` and those
it finds itself.

The practice forms in `bench/golden_forms` are made from public application
forms with company names removed. They are only for testing; the employers' own
questions stay theirs. The same is true for the questions in
`tools/question_matcher/questions.tsv` and `test.tsv` that come from public forms.

Company names and trademarks belong to their owners. Job Radar is not connected
to, or approved by, any company or job site it names.

The optional question matcher downloads the model
[bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5) by BAAI (MIT).

Python libraries are not part of this repository. `pip` downloads them, each
under its own licence.
