# Phase 1 evidence

Collected on 10 December 2026. This is an evidence record, not report prose or
slide content. The owner approved this evidence for Phase 2 drafting on
10 December 2026. Numeric results live in
[metrics.json](metrics.json). Never use a missing value as zero.

## Evidence index

| ID | Finding | Evidence kind |
| --- | --- | --- |
| EV-STATE-01 | Reviewed commit, local files and safety limits | Git and tool observations |
| EV-ORIGIN-01 | Prior work and current contribution must be kept separate | Owner's account and source review |
| EV-FLOW-01 | Classification and recommendation share articles, not a label-driven ranker | Source and real reader responses |
| EV-HEALTH-01 | Four local services answered their readiness checks | Newly run |
| EV-DEMO-01 | A new browser reader had no stored history and received news | Newly run |
| EV-DEMO-02 | Three chosen interests changed the feed and survived reload | Newly run |
| EV-DEMO-03 | All three ranking methods and Yesterday returned real articles | Newly run |
| EV-COLD-01 | User cold start works within the snapshot; automatic new-item indexing is not shown | Source and demo limits |
| EV-MODEL-01 | Word, reduced and neural article representations exist | Source and saved training record |
| EV-EVAL-01 | Current recommendation quality is unavailable | Evaluation and artifact audit |
| EV-HISTORY-01 | Earlier ranking numbers lack their original local artifacts | Documentation only |
| EV-CLASSIFIER-01 | The deployed classifier has a saved AI-label test, not a human-label test | Saved artifact |
| EV-POC-03 | Alternative clustering was tested offline; its overall gate failed | Saved artifact and source |
| EV-POC-05 | Event grouping was tested offline; human grading is pending | Saved artifact and source |
| EV-POC-06 | Association rules were mined offline; human usefulness is pending | Saved artifact and source |
| EV-SIM-01 | AI-simulated ranking and cold-start scores for 20 synthetic readers | Newly run, AI-simulated |
| EV-SIM-02 | AI-simulated support, confidence and lift over story groups | Newly run, AI-simulated |
| EV-HUMAN-01 | One owner's blind grades of real top-5 lists for 5 interests | Newly run, one human reader |
| EV-HUMAN-02 | Support, confidence and lift over the owner's graded story groups | Newly run, one human reader |
| EV-SYLLABUS-01 | Exact syllabus names are mapped below | Supplied image and source |
| EV-CHOICE-01 | The evidence does not establish a current ranking winner | Reconciled finding |
| EV-TEST-01 | Focused tests passed; the full repository suite was not run | Newly run |
| EV-CAPTURE-01 | Two real screenshots and the For-you response were saved | Newly run |

## EV-STATE-01 - Reviewed state and scope

- Reviewed commit: `4ad254dda04ddf6c833f6cd0c141354df78195a1`.
- `git status --short` was empty at the start.
- The test state also includes the new `submission/` files and the small SUB.1
  tracking edits in [the roadmap](../../docs/project/roadmap.md).
- No application code, model, dependency or production setting was changed.
- Existing local services were reused. None was started, refreshed or stopped.
- No training, database write command, model download or tool install was run.
- No secret file was opened. The probes did not load the app's settings files.
- The news examples came from the running local product. Interest choices were
  made for this test. No real reader account or customer history was used.
- `.agent/config.yml` is absent. No tracker setting was invented or created.
- One read-only helper audited evaluation sources and saved numeric artifacts.
  The lead ran the demo, reconciled the findings and owns this evidence record.
- Only a generic Playwright documentation query went to Context7. No project
  source, data, diagram or credentials were sent to a hosted documentation tool.

The saved training and proof-of-concept artifacts below are local, Git-ignored
files. They are not contained in the reviewed commit. Their file hashes are
recorded in [metrics.json](metrics.json). A hash is a file fingerprint.

The live web and ranker source files matched the checkout by SHA-256:

| File | Live and checkout SHA-256 |
| --- | --- |
| [web/app.py](../../server/src/newsbot_server/web/app.py) | `cb67d47ee45e823f7489938a54f6a5366564cda85a77947241f7f4a24c7c4e22` |
| [core/ranker.py](../../server/src/newsbot_server/core/ranker.py) | `a65b805896d9ddc9114d0ed5413e86af959ddf8c4aeced69839fa40a0b89b56e` |
| [newsrec/api.py](../../ml/src/newsrec/api.py) | `bf37bdfdd4ea0089b2604d063a0d84aae19670391181563c4b14c9f1afed7cef` |
| [newsrec/index.py](../../ml/src/newsrec/index.py) | `59e8cfea1e6344b808957c9c481a30a39e01f9558165bda3f87774232f06f8f6` |

This checks those four serving files. It does not certify every container file
or the collector binary against the commit.

## EV-ORIGIN-01 - Prior work versus this semester

The owner states that Mohamed Riaz built a news classifier last semester.
This is the source for that history, not an inference from Git names.

The reviewed implementation adds content-based recommendation: it compares
article content with chosen stories. It includes unsupervised representations,
content groups, explicit interests and a no-history starting path
([model.py:165](../../ml/src/newsrec/model.py#L165),
[index.py:148](../../ml/src/newsrec/index.py#L148)).
The offline trials below are separate experiments, not extra live-reader features.

The currently loaded classifier is V4. Its identity is confirmed by health output.
The review does not prove that this exact model file was last semester's artifact.
Do not present its saved test score as last semester's score without that evidence.
Individual implementation credit and team division remain the owner's account.

Team details supplied by the owner:

- Mohamed Riaz and Aravapalli Naga Venkata Sai Anudeep.
- Subject: Unsupervised Machine Learning and Recommendation Systems.
- Course code: UX25CS631B. Section: RR-GL-Batch1.

## EV-FLOW-01 - Actual data flow

| Stage | What the reviewed code does | Source |
| --- | --- | --- |
| Collector entry | Starts the configured collector program and builds collection services | [main.go:39](../../collector/cmd/api/main.go#L39) |
| Classification | Sends article title, summary and body to the classifier before storage. It stores predicted topic, confidence, model version, clean text and detected language when available | [processor.go:65](../../collector/internal/processor/processor.go#L65), [processor.go:124](../../collector/internal/processor/processor.go#L124), [classifier api.py:75](../../ml/classifier/app/api.py#L75) |
| Snapshot input | Reads bounded article fields and source-domain tags from MongoDB. It cleans raw text and checks language itself | [data.py:99](../../ml/src/newsrec/data.py#L99) |
| Article features | Fits weighted word features on older training groups, reduces their size, and learns neural features without topic labels | [model.py:165](../../ml/src/newsrec/model.py#L165), [model.py:253](../../ml/src/newsrec/model.py#L253) |
| Content groups | Fits eight MiniBatchKMeans groups on neural training vectors; names them using frequent weighted words | [model.py:322](../../ml/src/newsrec/model.py#L322) |
| Ranking | Uses chosen article vectors, or the no-history news path; filters windows and excludes blocked story groups | [index.py:148](../../ml/src/newsrec/index.py#L148) |
| Reader server | Sends the request to the ranker, then fetches the returned article IDs from MongoDB in rank order | [ranker.py:407](../../server/src/newsbot_server/core/ranker.py#L407) |
| Browser | Starts the real app, keeps a snapshot-specific local profile, and sends likes, dislikes and viewed IDs in requests | [main.tsx:8](../../frontend/src/main.tsx#L8), [store.ts:298](../../frontend/src/reader/store.ts#L298), [store.ts:609](../../frontend/src/reader/store.ts#L609) |

**Important correction:** classifier topics do not drive the current ranker.
The snapshot projection does not request classifier topic, confidence or model
version. It does not read the stored `clean_*` fields either
([data.py:117](../../ml/src/newsrec/data.py#L117)).
The reader can return a supervised `topic` beside an unsupervised `group`
([articles.py:118](../../server/src/newsbot_server/core/articles.py#L118),
[app.py:339](../../server/src/newsbot_server/web/app.py#L339)).
These fields have different meanings.

The live returning-reader results included articles without
`classification_status`. See
`live_demo.classification_status_missing_in_returned_rows` in the numeric record.
This proves that successful classification is not required for recommendation.
Safe wording is "news recommendation alongside the earlier classification
service", not "recommendations are computed from classifier labels".

The tested path was browser -> reader -> ranker snapshot -> MongoDB -> browser.
A newly ingested article's full trip through classification and snapshot refresh
was **not tested**. Readiness is not a one-hour freshness measurement.

## EV-HEALTH-01 - Existing local services

All four readiness routes returned HTTP 200 in the final probe:

| Service | Address | Reported identity or checks |
| --- | --- | --- |
| Classifier | `http://127.0.0.1:8000/health/ready` | `v4-ai-072b01a9ceaf-hybrid_svc` |
| Ranker | `http://127.0.0.1:8001/health/ready` | `demo-20261210T074758Z` |
| Collector | `http://127.0.0.1:8080/health/ready` | MongoDB `ok` |
| Reader | `http://127.0.0.1:8090/health/ready` | MongoDB and ranker `ok` |

Raw safe responses are in [local-demo.json](logs/local-demo.json). Its timestamp
applies to the saved counts. Fresh and archive counts change with the clock,
even when the snapshot does not change.

## EV-DEMO-01 - New reader with no history

**Result: pass for the existing-index recommendation path.**

- Opened a newly named isolated browser context:
  `submission-new-reader-20261210-1447`.
- Observed no `afterline:` local-storage keys before choosing anything.
- The real page showed "Latest news", zero likes and zero not-interested choices.
- The explicit API probe sent empty `liked`, `disliked` and `viewed` arrays,
  method `tfidf`, window `fresh`, and limit 25.
- Every returned item had reason `Newest verified news`.
- The probe checked the actual publication ages: at least zero and at most
  30 days. It also checked the date-verification flags.
- IDs, scores, dates, source names and classification fields are saved. Article
  bodies and summaries are not copied into the log.

Evidence: [browser-session.json](logs/browser-session.json),
`new_reader_no_history` in [local-demo.json](logs/local-demo.json).
Screenshot: [fresh-empty-history.png](screenshots/fresh-empty-history.png), a
later capture of the same snapshot with empty reader storage (EV-CAPTURE-01).
The implementation's empty profile has three empty ID lists
([normalise.ts:42](../../frontend/src/reader/normalise.ts#L42)).
The no-profile news branch is
[index.py:170](../../ml/src/newsrec/index.py#L170).

## EV-DEMO-02 - Returning reader with known interests

**Result: pass for browser-local persistence and personalized retrieval.**

The tester checked three real stories in "Choose interests" and pressed
"Add 3 interests". These are synthetic test choices, not a claim about a real
reader's interests. The exact IDs are in the browser log.

The page changed to "For you". A temporary browser request observer recorded
the actual request body, HTTP 200, no missing MongoDB rows and the ordered
25 returned IDs. All item reasons were `Based on your selections`.
The UI returned IDs match the matching command-line probe.

Reloading the page kept the same three likes and showed "For you" again.
This proves browser-local persistence, not account-based storage.
Sign-in was disabled locally. The API's `signed_in: true` refers to its local
reader mode, not a tested Google session.

The repeated TF-IDF request returned the same ordered IDs. Its order differed
from the empty-history feed. Neither observation proves usefulness.

Evidence: [browser-session.json](logs/browser-session.json),
`returning_reader_tfidf` and `returning_reader_repeat_tfidf` in
[local-demo.json](logs/local-demo.json);
[store.ts:1351](../../frontend/src/reader/store.ts#L1351).
Screenshot: [for-you-three-interests.png](screenshots/for-you-three-interests.png).
Saved UI response: [for-you-ui-response.json](logs/for-you-ui-response.json),
the same 25 IDs in the same order (EV-CAPTURE-01).

## EV-DEMO-03 - Methods and Yesterday

**Result: all six recorded API scenarios passed.**

The same three interests were used with TF-IDF, SVD and Neural. Each returned
25 real articles with no missing database rows. The seed interests were excluded.
The exact rows and scores are in [local-demo.json](logs/local-demo.json).
Scores from different representations must not be treated as comparable quality
scores.

A separate empty-history Yesterday request returned ten articles. Their India
publication dates matched the returned edition date. This is a per-request
edition, not proof that stored per-reader editions exist.

## EV-COLD-01 - What cold start means here

Cold start means making a useful starting choice when history is missing.

| Case | Finding | Limit |
| --- | --- | --- |
| New user, no history | Fresh and Yesterday start with recent verified news, subject to diversity rules | Not a popularity model; no measured usefulness |
| New user chooses interests | Explicit story choices become likes and supply a content profile | No other users' histories are used |
| Returning browser reader | Snapshot-specific likes survive reload | A new snapshot uses a different profile key |
| New item without clicks | An article already in the snapshot can be scored from content | This is not online ingestion of a new item |
| Item outside the snapshot | No on-request feature transformation or index insertion exists in the reviewed ranker | Item cold start outside the snapshot is unsupported here; no item was inserted for a test |

Sources: [index.py:42](../../ml/src/newsrec/index.py#L42),
[index.py:148](../../ml/src/newsrec/index.py#L148),
[constants.ts:42](../../frontend/src/reader/constants.ts#L42).
Unknown seed IDs are rejected, not silently turned into a successful cold-start
response. Focused tests covered that behavior.

## EV-MODEL-01 - Saved representation training

Representations are numeric descriptions of an article.

- TF-IDF gives more weight to distinctive words.
- SVD, Singular Value Decomposition, reduces a large word vector to fewer values.
- A denoising autoencoder learns to reconstruct its input through a smaller
  middle layer after noise is added during training.
- Cosine similarity compares vector directions. The mean liked-article vector
  supplies the positive profile. Dislikes apply a separate penalty.

Sources: [model.py:165](../../ml/src/newsrec/model.py#L165),
[model.py:253](../../ml/src/newsrec/model.py#L253),
[index.py:159](../../ml/src/newsrec/index.py#L159).

`recommender_saved_training` in [metrics.json](metrics.json) records the current
saved model's split, seed, architecture and loss. Older story groups train the
representations; later or crossing groups validate them. This is not a reader
relevance test. The logged reconstruction loss says how well feature values
were reconstructed, not whether recommendations were useful.

## EV-EVAL-01 - Fair evaluation and what is missing

**No multi-reader ranking-quality result is available. The only human
judgements are one owner's blind grades (EV-HUMAN-01).**

The local audit found no current frozen cases and relevance judgements. Ground
truth means the answers used to judge a result, such as a reader marking a story
useful. After the owner's request, two separate studies were added: an
AI-simulated study (EV-SIM-01) and a one-reader owner review (EV-HUMAN-01).
Neither fills the `null` entries below. Those stay reserved for the existing
evaluator's frozen, judged cases.

The existing evaluator can compare the same cases across methods at K=5, where K
is the number of results checked. Its useful Precision@5 counts grade-2 results
among the first five. Its pooled NDCG@5 rewards useful stories appearing early,
using the combined retrieved result pool as its ideal ordering. It is not a
full-catalogue relevance measure.

The evaluator samples the whole indexed snapshot, not only its representation
validation rows. It includes individual article queries and artificial
three-like profiles. Such profiles do not establish collaborative filtering,
which learns from patterns across different users' feedback.

Sources:
[evaluate.py:265](../../ml/src/newsrec/evaluate.py#L265),
[evaluate.py:345](../../ml/src/newsrec/evaluate.py#L345),
[evaluate.py:385](../../ml/src/newsrec/evaluate.py#L385).

TF-IDF is the existing meaningful content baseline. All three live methods ran
against the same index and interests, but that is only a functional comparison.
No new Precision, Recall or NDCG value is justified without the required labels.
Recall also needs the total relevant set. The unavailable entries are `null` in
`current_recommender_quality`.

The benchmark was not run just to produce numbers: its category-proxy input is
missing, and the original historical snapshot is missing too. The reviewed
benchmark writes intermediate files before reaching its category-proxy step
([evaluate.py:318](../../ml/src/newsrec/evaluate.py#L318)).
No incomplete benchmark output is presented as success.

## EV-HISTORY-01 - Earlier ranking results

[recommender-results.md:27](../../docs/project/recommender-results.md#L27)
and [its result tables](../../docs/project/recommender-results.md#L76) record
three different studies. Their values are retained only under
`historical_documentation_only` in the numeric record.

| Study | Recorded ground truth | What it cannot establish |
| --- | --- | --- |
| Human pilot | Two judged cases; the document says "the user" rated them independently | A broad current-quality estimate; distinct grader count is not independently verified |
| AI proxy | One AI grading pass over the larger case pool | Human usefulness; AI and human grades must stay separate |
| Category proxy | Agreement with old classifier training categories | Reader relevance or held-out classifier accuracy |

The original `ml/artifacts/recommender/stories-002/` directory is absent.
That includes its manifest, training record, frozen articles, benchmark,
evaluation cases, judgement sheets and scored relevance files.
The separate prerequisite `ml/data/snapshots/v2-001/articles.parquet` is also
absent. Historical original-source checks and exact rescoring are therefore
blocked.

The historical representation training split is not a held-out ranking split.
Those scores cannot be mixed with the latest snapshot, with classifier F1 or
with neural reconstruction loss. No chart may label them as newly verified
current results.

## EV-CLASSIFIER-01 - Separate supervised evaluation

The saved V4 manifest records a stratified test against AI-generated labels.
Its exact sample sizes, seed and scores are in
`classifier_saved_ai_label_test` in [metrics.json](metrics.json).
Macro-F1 averages a class-by-class balance of precision and recall.

This is a supervised classification result. It is not a recommendation score,
human-validated quality or proof about the previous semester's exact artifact.
Source: [model manifest:885](../../ml/models/classifier/v4-ai-072b01a9ceaf/manifest.json#L885),
[model card:52](../../ml/models/classifier/v4-ai-072b01a9ceaf/model-card.md#L52),
[label provenance](../../data/labels/README.md#L31).
The recorded corpus and dataset hashes were not recomputed in this phase.

## Offline experiments, not live-reader features

### EV-POC-03 - Clustering comparison

K-Means groups nearby vectors. WCSS measures how spread out those groups are.
Silhouette compares within-group closeness with separation from other groups.

POC.3 compared MiniBatchKMeans and full K-Means on the same saved neural vectors
within each of three snapshots. It used fixed cluster count, seeds and silhouette
samples. Seed agreement improved, but agreement after a snapshot rebuild failed
the stated gate. `offline_poc3_clustering` records the values and unchanged bars.
It does not prove that eight is the best number of groups.

Sources: [poc3_clusters.py:39](../../ml/poc/poc3_clusters.py#L39),
[comparison:122](../../ml/poc/poc3_clusters.py#L122),
[rebuild:229](../../ml/poc/poc3_clusters.py#L229),
[saved result](../../ml/artifacts/poc/poc-3/dba5e36/rescored/result.json).

### EV-POC-05 - Event grouping

POC.5 tested DBSCAN, which groups dense nearby points, and average-linkage
hierarchical grouping. The latter runs inside bounded connected candidate
components. It is not an unrestricted hierarchy over the full corpus.

The saved offline trial selected average linkage at its stated cut. The tested
DBSCAN settings exceeded the allowed largest-group size. More grouped articles
means greater grouping coverage, not proven event accuracy. Human same-event
grading is still pending.

Sources: [poc5_events.py:378](../../ml/poc/poc5_events.py#L378),
[saved result](../../ml/artifacts/poc/poc-5/6ba8335/trial/result.json).
Numeric reference: `offline_poc5_event_grouping`.

### EV-POC-06 - Association rules

An article basket is a set of items found together in a story, such as names
and its V4 topic. FP-Growth finds frequently co-occurring itemsets.
Support is how often an itemset occurs. Lift compares joint occurrence with
what independent occurrence would predict.

POC.6 actually calls FP-Growth for article baskets. Follow-up rules use separate
exact pair counting. Its saved count and timing checks pass. Human usefulness
is untested. The rule and link grading session is
planned for 17 December, after the presentation date in the roadmap.

Sources: [poc6_rules.py:348](../../ml/poc/poc6_rules.py#L348),
[follow-ups:473](../../ml/poc/poc6_rules.py#L473),
[saved result](../../ml/artifacts/poc/poc-6/74b6976/trial/result.json).
Numeric reference: `offline_poc6_association_rules`.

## AI-simulated study (added at the owner's request)

**Everything in this section is AI-simulated. It is not real reader feedback
and not human ground truth.** The owner asked for synthetic data because there
was no time to collect real reader feedback. This label must appear in the
report and on every slide that shows these numbers.

### EV-SIM-01 - AI-simulated ranking and cold-start scores

What was done, in order:

1. **Readers written first.** Copilot (an AI) wrote 20 synthetic readers
   ("personas"), each with one interest and keywords, before any ranking was
   requested ([personas.json](simulated/personas.json)).
2. **Likes picked by a fixed rule.** Each reader "liked" the 3 newest snapshot
   articles whose title contains one of its keywords as a whole word. The rule
   was fixed in advance, so some odd likes were kept (for example, two of the
   "startups" likes are off-topic).
3. **Four lists per reader from the running ranker.** TF-IDF, SVD and neural
   each ranked the Fresh window with the 3 likes. A fourth "cold start" list used
   no likes. The cold-start list was the same for all three methods (newest
   verified articles), so it is scored once
   ([rankings.json](simulated/rankings.json)).
4. **Blind grading.** All four lists were merged, duplicates removed, and
   shuffled without method names ([blind-pool.md](simulated/blind-pool.md)).
   The same AI graded each of the 332 reader-article pairs: 2 = clearly matches
   the interest, 1 = loosely related, 0 = unrelated
   ([grades.jsonl](simulated/grades.jsonl)).
5. **Scoring** with [simulate_eval.py](simulated/simulate_eval.py) `score`:
   Precision@5 and pooled NDCG@5 (same formula as
   [evaluate.py:385](../../ml/src/newsrec/evaluate.py#L385)), with 95% bootstrap
   intervals over readers and paired method differences.

Results, at K=5 over 20 readers (numbers in `ai_simulated_evaluation.summary`):

- TF-IDF and SVD scored about the same. Their paired NDCG@5 difference has a
  95% interval that crosses zero (5 wins, 10 ties, 5 losses).
- Both scored higher than the neural method. Only SVD minus neural has a 95%
  interval above zero; TF-IDF minus neural crosses zero.
- The cold-start list scored close to zero. A newest-first list is not about
  any one reader's interest, so personal likes clearly helped here.

How we know, and what it cannot prove:

- **Same AI wrote and graded.** Blinding hides the method only. The grader knew
  each reader's interest because it wrote it.
- **The AI is a weak judge.** In the earlier proxy study it agreed exactly with
  the owner's grades only 8 times out of 20
  ([recommender-results.md:111](../../docs/project/recommender-results.md#L111)).
- **Possible bias toward word matching.** Likes were chosen by title keywords,
  and grading used visible text. That may favour TF-IDF and SVD, which match
  words, over the neural method.
- **Small and narrow.** 20 readers, one snapshot, one window, K=5.
- **Recall@5 is unavailable,** because the full set of relevant articles per
  reader was not judged.
- Pooled NDCG compares against the best order inside the graded pool, not the
  whole catalogue.

Command, from the repository root (no `.env` file is read):

```sh
NEWS_ENV_FILE=/nonexistent ml/.venv/bin/python -B submission/evidence/simulated/simulate_eval.py rank
NEWS_ENV_FILE=/nonexistent ml/.venv/bin/python -B submission/evidence/simulated/simulate_eval.py score
```

`rank` needs the local ranker running; `score` only reads files.
Numeric reference: `ai_simulated_evaluation`.

### EV-SIM-02 - AI-simulated support, confidence and lift

Market basket analysis looks for items that appear together. Here, one
**basket** is one synthetic reader. Its items are the story groups of the
articles graded 2 for that reader. Story groups come from the live unsupervised
clustering (EV-MODEL-01); there are 8 of them.

- **Support** = share of baskets that contain the items.
- **Confidence** of "if A then B" = support(A and B) ÷ support(A).
- **Lift** = confidence ÷ support(B). Above 1 means A and B appear together
  more often than chance.

Rules were kept when support ≥ 0.10, confidence ≥ 0.5 and lift > 1. Two rules
passed (values in `ai_simulated_evaluation.association_rules.kept_rules`).
The stronger one rests on only 3 of 20 baskets.

Limits: the groups are broad and mixed (one group holds stock-market, phone
and crypto stories), the baskets come from AI grades, and 20 baskets is tiny.
These rules only **show how the metrics are computed**. They do not show useful
reading suggestions. Counting was exact, by plain Python, not the FP-Growth
library, because mlxtend is not installed and nothing new was installed. For
item pairs, exact counting gives the same support, confidence and lift.

## Owner review (one human reader)

**This is real human judgement from one team member, Mohamed Riaz.** It is a
single-reader check, not a general result. It is kept apart from the
AI-simulated study: different files, a different metrics key
(`human_owner_evaluation`) and no merged numbers.

### EV-HUMAN-01 - Owner's blind grades of real top-5 lists

What was done, in order:

1. **Owner's interests.** The owner named five: technology, AI, politics,
   quantum computing and machine learning.
2. **Candidate stories by a fixed rule.** For each interest,
   [owner_eval.py](human/owner_eval.py) `candidates` listed the 8 newest Fresh
   stories whose title (machine learning: display text) matched a fixed
   keyword pattern ([candidates.json](human/candidates.json)).
3. **Owner picked the likes.** The owner ticked the stories he would read. The
   counts differ by interest: technology 4, AI 5, politics 2, quantum computing 8,
   machine learning 8 ([owner-likes.json](human/owner-likes.json)).
4. **Four lists per interest from the running ranker.** `rank` asked TF-IDF,
   SVD and neural for a Fresh top 5 with those likes. A fourth "cold start" list
   used no likes; it is one shared list for all five interests
   ([rankings.json](human/rankings.json)). No liked story appeared in any list.
5. **Blind grading.** Each interest's lists were merged, duplicates removed and
   shuffled with seed 20261211, without method names
   ([blind-pool.md](human/blind-pool.md)). The owner graded all 84
   interest-story pairs from headline and source only: 2 = want to read,
   1 = maybe, 0 = not for me. The answers were copied exactly into
   [grades.jsonl](human/grades.jsonl).
6. **Scoring** with `score`: Precision@5 and pooled NDCG@5, the same formulas
   as EV-SIM-01, plus paired per-interest NDCG@5 differences.

Results at K=5 over 5 interest profiles (numbers in
`human_owner_evaluation.summary` and `per_profile`):

- **Personal likes clearly helped.** Every method had a far higher mean than
  the cold-start list. TF-IDF beat cold start on NDCG@5 for all 5 interests;
  SVD and neural beat it for 4 of 5 (not politics). For politics the owner
  graded two cold-start stories as 2.
- **No method winner.** TF-IDF had the highest means, but the paired results
  are mixed: TF-IDF beat SVD on 3 of 5 interests, and lost to neural on 3 of 5
  (1 tie). Its mean lead over neural comes from one interest, politics.
- **The two studies order the methods differently.** Here neural scored above
  SVD on average; in the AI-simulated study SVD scored above neural. With 5
  profiles and one grader, neither order is settled.

How we know, and what it cannot prove:

- **One grader, who built the system.** He knows how it works, chose the likes
  himself and had already seen the TF-IDF For-you page. Blinding hides the
  method only.
- **Tiny sample.** 5 profiles, 84 pairs, one snapshot, one window, K=5. No
  confidence interval was computed; it would not be meaningful.
- **Headline-only judgement.** Grades rest on headline and source, not the full
  article.
- **Uneven profiles.** Likes per interest range from 2 to 8, and some liked
  stories count for two interests.
- **Recall@5 is unavailable,** because the full set of relevant articles per
  interest was not judged. Pooled NDCG compares against the best order inside
  the graded pool, not the whole catalogue.

Command, from the repository root (no `.env` file is read):

```sh
NEWS_ENV_FILE=/nonexistent ml/.venv/bin/python -B submission/evidence/human/owner_eval.py candidates
NEWS_ENV_FILE=/nonexistent ml/.venv/bin/python -B submission/evidence/human/owner_eval.py rank
NEWS_ENV_FILE=/nonexistent ml/.venv/bin/python -B submission/evidence/human/owner_eval.py score
```

`candidates` and `rank` need the local ranker running. `score` only reads files.
Rerunning `candidates` or `rank` overwrites the saved inputs; their hashes are in
`human_owner_evaluation.inputs_sha256`. Numeric reference: `human_owner_evaluation`.

### EV-HUMAN-02 - Support, confidence and lift on owner grades

The same market-basket method as EV-SIM-02, on real owner grades. One
**basket** is one interest profile. Its items are the story groups of the
articles the owner graded 2. Thresholds are unchanged: support ≥ 0.10,
confidence ≥ 0.5, lift > 1.

Twelve rules passed (`human_owner_evaluation.association_rules.kept_rules`).
There are only 5 baskets, so one basket is 0.2 support. The highest-lift rules
rest on a single basket. These rules **show how support, confidence and lift
are computed on real grades**. They are not a stable finding and not a live
suggestion feature.

## EV-SYLLABUS-01 - Exact names and mapping

The supplied image was opened successfully:
`/Users/riaz/Desktop/subject_2__unsupervised_learning__recommendation_system.png`.
No matching workspace image was found. Mapping is **not pending**.
The names below are copied from the image. Line wrapping is removed.
The image uses "Minkowski" in the hands-on text.

| Exact chapter name | Exact subtopic names from the image | Verified connection and reason |
| --- | --- | --- |
| Overview of Unsupervised learning | Concept of clustering; Application of clustering; Types of Unsupervised models; K-Means; Agglomerative; DBSCAN | Live content groups use a MiniBatchKMeans variant. POC.3 and POC.5 test alternatives offline. They group articles without reader relevance labels; this does not establish good topics. EV-MODEL-01, EV-POC-03, EV-POC-05 |
| Clustering algorithms | Measures of distance; Euclidean; Manhattan; Minkowski; K-mean clustering; Hierarchical Clustering; Density based clustering; Clustering metrics; WCSS; Silhouette score | Euclidean silhouette and WCSS appear in POC.3. Average linkage and DBSCAN appear in POC.5. They test compactness, separation and event grouping. Manhattan and a separately configured Minkowski experiment are not established in the reviewed implementation. EV-POC-03, EV-POC-05 |
| Dimensionality Reduction methods | Principal Component Analysis; Singular Value Decomposition; t-SNE and its applications | TruncatedSVD supplies compact article features before neural training. PCA and t-SNE are not established as implemented or measured here. No scatter plot is claimed. EV-MODEL-01 |
| Recommender Systems | Types of Recommender Systems; Popularity based recommendation; Content Based Filtering; Collaborative based recommendation engine; Evaluating Recommender and model refinement | Content-based ranking and its no-history path are live. The evaluator supports separately judged ranking comparisons. Popularity and collaborative models are not established; newest-first is not popularity. Evaluation: an AI-simulated study and a one-reader owner review score Precision@5 and pooled NDCG@5 for the three methods and the no-history path. EV-DEMO-01 through EV-EVAL-01, EV-SIM-01, EV-HUMAN-01 |
| Recommender Systems | Association Rule Mining; Market Basket Analysis; Apriori and FP Growth algorithm and its applications | FP-Growth runs only in the offline article-basket trial. This connects the basket idea to news, not shopping transactions. Apriori is not established as implemented. Offline rule mining is not a live personalized rule engine. The AI-simulated study and the owner review add small market-basket examples with support, confidence and lift over baskets of story groups, by exact counting. EV-POC-06, EV-SIM-02, EV-HUMAN-02 |

The hands-on items also name Pandas, Scikit-learn and cluster visualisation.
Their appearance in the syllabus does not prove that every hands-on task was
completed. No PCA, t-SNE, Apriori, popularity or collaborative result may be
added merely to fill the syllabus.

## EV-CHOICE-01 - Approach selection

**No current winner is established by relevance evidence.**

Observed implementation choices and defensible trade-offs:

- TF-IDF remains the service default
  ([api.py:17](../../ml/src/newsrec/api.py#L17)). It is a useful baseline because
  its word-based matching is easy to inspect.
- Content-based profiles do not need a large user-feedback table. This fits the
  verified no-history demo. It does not prove superiority over a collaborative model.
- SVD reduces feature size. The neural model studies another unsupervised
  representation. Their live availability is not evidence that they rank better.
- The saved offline clustering trials explain what was tried and what failed.
  A failed gate must stay failed in the submission.

The AI-simulated study (EV-SIM-01) does not change this. TF-IDF and SVD scored
about the same there, and both beat the neural method on pooled NDCG@5; only the
SVD-over-neural gap has a 95% interval above zero. Those are AI grades for
synthetic readers, so they cannot pick a winner for real readers.

The owner review (EV-HUMAN-01) does not pick a winner either. TF-IDF had the
highest means, but its paired results against SVD and neural are mixed, and the
two studies order SVD and neural differently. Both studies agree on one point:
lists built from the reader's likes scored far above the no-history list.

These are engineering reasons supported by source and observations. They are
not proof of the team's original personal motivation. The historical documented
TF-IDF lead is too limited and lacks original files; it must not become a current
"best model" claim.

## EV-TEST-01 - Exact commands and outcomes

Run these from the repository root. Existing dependencies were reused.
`NEWS_ENV_FILE` points to a nonexistent non-secret path so the test processes do
not load the app's settings file. Unit fixtures use made-up articles and services.

```sh
mkdir -p submission/evidence/logs submission/evidence/screenshots

cd ml
NEWS_ENV_FILE=/nonexistent/submission-no-settings .venv/bin/python -m pytest -q \
  tests/newsmlv2/test_recommendations.py \
  -k 'not keras and not benchmark and not manual and not acceptance and not proxy and not cli and not measurement and not settings' \
  > ../submission/evidence/logs/ml-tests.log 2>&1
cd ..

cd server
NEWS_ENV_FILE=/nonexistent/submission-no-settings .venv/bin/python -m pytest \
  -o addopts='' -q tests/test_ranker.py tests/test_web_reader.py \
  > ../submission/evidence/logs/server-tests.log 2>&1
cd ..

cd frontend
npm test -- test/controls.test.tsx test/store.test.ts test/reader.test.tsx \
  > ../submission/evidence/logs/frontend-tests.log 2>&1
cd ..

NEWS_ENV_FILE=/nonexistent/submission-no-settings go -C collector test \
  ./internal/processor ./internal/classifier \
  > submission/evidence/logs/collector-tests.log 2>&1

ml/.venv/bin/python -B submission/evidence/verify_local.py --liked \
  01a25ee9-c10b-7415-af6d-dfe991495fee \
  01a25ee9-ca2d-7767-9fff-da922ebfd026 \
  01a25ee9-6f32-75e6-8e7e-491c0be6a353 \
  > submission/evidence/logs/local-demo-command.log 2>&1
```

| Scope | Result | Durable output |
| --- | --- | --- |
| Selected ranker tests | 44 passed; exit 0. Collection confirmed 44 selected, 15 deselected | [execution log](logs/ml-tests.log), [collection log](logs/ml-test-collection.log) |
| Server reader and ranker client | 85 passed | [server log](logs/server-tests.log) |
| Browser profile, controls and reader unit tests | 41 passed across three files | [frontend log](logs/frontend-tests.log) |
| Collector processor and classifier client | Two packages passed | [collector log](logs/collector-tests.log) |
| Real local recommendation probe | Six scenarios passed; four health routes passed | [probe log](logs/local-demo-command.log), [structured results](logs/local-demo.json) |

The collection-only check reused the exact ML selector with
`-o addopts='' --collect-only -q`. It did not rerun the tests.
The full repository suite, training tests, production integration, live sign-in
and performance benchmarks were not run.

Two log redirections initially ran before the log directory existed. Those
runners did not start; both later ran successfully. The first demo-script attempt
used the Mac's Python 3.9 and failed on `datetime.UTC`; the recorded successful
command uses the project's Python 3.12. These were test setup errors, not product
failures.

### Local demo reproduction

1. Keep the existing app running at `http://127.0.0.1:8090/`.
2. Use a new isolated browser context, not a signed-in personal browser profile.
3. Confirm no `afterline:` local storage. Open Fresh and check "Latest news".
4. Choose the three story IDs above if the recorded snapshot is still active.
5. Confirm "For you", reload, and confirm the same three likes.
6. Run the exact probe command above. It saves the complete safe result projection.

The story IDs are tied to the recorded snapshot. A different snapshot needs
new explicit choices and a new evidence record, not a silent substitution.
Starting the app with [run.sh](../../run.sh) is documented in
[README.md](../../README.md), but startup was not rerun in this phase.

Configuration **names only**, not values:

- Classifier: `NEWSML_MODEL_DIR`, `NEWSML_API_KEY`.
- Ranker: `NEWSREC_MODEL_DIR`, `NEWS_RECOMMENDER_API_KEY`.
- Reader: `NEWS_AUTH_ENABLED`, `NEWS_PUBLIC_URL`, `NEWS_STATIC_DIR`.
- Database-backed services: `NEWS_MONGO_URI`, `NEWS_MONGO_DATABASE`.
- Test isolation: `NEWS_ENV_FILE`.

Sources: [ML settings guide](../../ml/README.md),
[server settings guide](../../server/README.md),
[settings.py:44](../../server/src/newsbot_server/core/settings.py#L44).
The HTTP probe needs no database login or private service key.
It sends the same-origin `Origin` header to the local reader.

## EV-CAPTURE-01 - Screenshots and tools

Two real screenshots of the running reader are saved. They are captures, not
mock pages. Both use snapshot `demo-20261210T074758Z`.

- [fresh-empty-history.png](screenshots/fresh-empty-history.png): the "Latest
  news" page for a reader with no history. Before capture, the reader's browser
  storage was empty and the page showed 0 likes and 0 not interested.
- [for-you-three-interests.png](screenshots/for-you-three-interests.png): the
  "For you" page after ticking the same three stories as EV-DEMO-02 in "Choose
  interests". It shows 3 likes and 0 not interested. It includes a publisher's
  news photo; crop or blur that photo before use in the PDF or slides.

The page's own recommendation request was saved as
[for-you-ui-response.json](logs/for-you-ui-response.json). It returned the same
25 article IDs in the same order as EV-DEMO-02.
[browser-session.json](logs/browser-session.json) `saved_captures` records the
file hashes and checks.

On the first run, Chrome DevTools could not save inside this repository. The
owner then added the repository as that tool's filesystem root. The agent did
not change tool or browser settings, and no application file was changed.

The first integrated-browser handle expired, so the usable demo ran in the
separate Chrome DevTools isolated context. No Playwright package was installed.
No diagram was drafted or sent to Mermaid during Phase 1.

## Evidence gate

**Evidence approved for Phase 2 drafting on 10 December 2026, with gaps
clearly recorded.**

Decisions or missing evidence that affect the later submission:

1. The current ranker does not depend on classifier labels. Keep that correction
   in the report and architecture.
2. Multi-reader ranking-quality metrics are unavailable. The only human
   judgements are one owner's blind grades (EV-HUMAN-01, EV-HUMAN-02). Show them
   as "Owner review (1 reader, 5 interests)", never merged with the simulated
   study. Historical ranking originals must be restored for exact rescoring, or their
   numbers must remain reported, unverified history rather than a verified
   comparison. The AI-simulated scores (EV-SIM-01, EV-SIM-02) may be shown in
   the PDF and PPT under the short label "Simulated-reader study". The repository
   keeps the full "AI-simulated" label and the `ai_simulated_evaluation` key; these
   names do not appear in the PDF or PPT. The report's method section and one
   slide's speaker notes must still state once, in plain words, that an AI
   assistant wrote the readers and graded the results, with the earlier 8/20
   AI-versus-human agreement and the other limits.
3. Multi-reader relevance, event-group and rule-usefulness grading is not
   complete. Do not claim those acceptance targets passed.
4. Two real screenshots are saved (EV-CAPTURE-01). One needs its publisher
   photo cropped or blurred before use.
5. Fresh ingestion-to-recommendation timing, automatic snapshot updates and real
   Google sign-in are not proved by this session. By owner decision, Google
   sign-in stays untested and the historical originals are not restored.

Record consistency checks passed:

```sh
ml/.venv/bin/python -B submission/evidence/verify_record.py
```

The [verification record](logs/record-verification.json) checks numeric-source
hashes, live result counts, exact date checks, browser/probe agreement, metric
evidence IDs, local links, test logs and the working-tree scope. It also checks
that content and final deliverable folders have not been created.
The [checker source](verify_record.py) and [demo probe](verify_local.py) are reusable.
The checker's result is a record-integrity check, not a new model evaluation.

The temporary test browser page was closed. Existing services remain running.
Full content and deliverable builds remain unstarted. The next approval is
`Approve evidence`.
