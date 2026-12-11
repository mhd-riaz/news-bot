# Personalised News Recommendation with Cold-Start Support

## Part A — Project report

### Cover

**Personalised News Recommendation with Cold-Start Support**

**Subject:** Unsupervised Machine Learning and Recommendation Systems  
**Course code:** UX25CS631B  
**Section:** RR-GL-Batch1  
**Team:** Mohamed Riaz and Aravapalli Naga Venkata Sai Anudeep  
**Submission evidence reviewed:** 10 December 2026

### Abstract

This project adds a content-based news recommender to a local news reader. A
reader can like stories and receive a ranked Fresh feed. A new reader with no
likes starts with recent verified news instead. The live ranker offers TF-IDF,
Singular Value Decomposition (SVD), and neural article representations. It
groups articles without using topic labels.

The earlier news classifier is a separate supervised service. The reviewed
ranker does not use its topic predictions. A local demo passed six API
scenarios, and focused tests passed for the ranker, reader, front end, and
collector. Two separate relevance studies were also recorded: one with
simulated readers and one graded by a single team member. Neither proves which
method is best for real readers. The results are useful for showing how the
metrics work, not for claiming general performance. [EV-FLOW-01, EV-DEMO-01,
EV-DEMO-02, EV-DEMO-03, EV-EVAL-01, EV-SIM-01, EV-HUMAN-01, EV-TEST-01]

### 1. Problem and objectives

News readers face more articles than they can read. A useful reader should help
them find stories that match their interests, while still giving new readers a
starting feed before they have a history.

The project objectives are:

1. Represent article content in a form that can be compared.
2. Rank news using stories the reader chooses as interests.
3. Give a new reader a useful starting path when there are no likes.
4. Compare methods only where the saved evidence supports a fair comparison.
5. Test association-rule measures—support, confidence, and lift—on clearly
   labelled story baskets, without presenting a small study as a live feature.

The demo verifies that the application returns recommendations. Relevance
metrics need judgements about whether a reader wanted each story. A successful
request is not, by itself, proof that its recommendations are useful.
[EV-DEMO-01, EV-DEMO-02, EV-EVAL-01]

### 2. What carried over, and what this semester adds

The owner reports that Mohamed Riaz built a news classifier last semester for
the Supervised Learning Classification subject. That is the source for the
project history; the repository does not prove that the currently loaded
classifier model is the exact previous-semester file. [EV-ORIGIN-01,
EV-CLASSIFIER-01]

This semester's reviewed work is the content-based news recommender, its reader
profile path, the no-history path, and the offline experiments described in
this report. The live reader sends likes, dislikes, and viewed IDs to the
recommendation service. The ranker can use TF-IDF, SVD, or neural article
representations. It does not read the classifier's stored topic, confidence,
or model-version fields when building its snapshot. The safe description is
"news recommendation alongside the earlier classification service," not
"recommendations computed from classifier labels." [EV-FLOW-01, EV-COLD-01,
EV-MODEL-01]

The reviewed app also has article groups and offline tests of clustering,
event grouping, and association rules. These do not make those experiments
live reader features. Some saved offline gates failed, and human usefulness
grading is still open. [EV-POC-03, EV-POC-05, EV-POC-06]

### 3. Syllabus mapping

The chapter and subtopic names below are copied from the supplied syllabus
image. A topic is not claimed just because it appears in the syllabus.
[EV-SYLLABUS-01]

| Exact chapter | Exact syllabus subtopics | Connection in this project |
| --- | --- | --- |
| Overview of Unsupervised learning | Concept of clustering; Application of clustering; Types of Unsupervised models; K-Means; Agglomerative; DBSCAN | The live recommender uses MiniBatchKMeans-based article groups. Offline proofs tested clustering alternatives. A group is not proof of a good topic or event. |
| Clustering algorithms | Measures of distance; Euclidean; Manhattan; Minkowski; K-mean clustering; Hierarchical Clustering; Density based clustering; Clustering metrics; WCSS; Silhouette score | The offline trials measured WCSS and Euclidean silhouette, and tested average-linkage hierarchical grouping and DBSCAN. Manhattan and a separately configured Minkowski experiment are not established in the reviewed implementation. |
| Dimensionality Reduction methods | Principal Component Analysis; Singular Value Decomposition; t-SNE and its applications | TruncatedSVD reduces word-feature size before neural training. PCA and t-SNE were not established as implemented or measured here. |
| Recommender Systems | Types of Recommender Systems; Popularity based recommendation; Content Based Filtering; Collaborative based recommendation engine; Evaluating Recommender and model refinement | Content-based ranking and its no-history path are live. The studies use Precision@5 and pooled NDCG@5. Popularity-based and collaborative recommenders are not established; newest-first is not a popularity model. |
| Recommender Systems | Association Rule Mining; Market Basket Analysis; Apriori and FP Growth algorithm and its applications | The offline article-basket proof uses FP-Growth. The two small reader studies use exact pair counting for support, confidence, and lift. Neither is a live personalized rule engine. Apriori is not established as implemented. |

The syllabus also names Pandas, Scikit-learn, and cluster visualisation in its
hands-on items. Their appearance in the syllabus does not prove that every
hands-on task was completed. [EV-SYLLABUS-01]

### 4. Architecture

The two figures below are the complete architecture views for this submission.
The first shows the system at a high level. The second expands its major blocks
one level deeper. The classifier returns supervised labels to the collector;
there is no classifier-label input to the current ranker. Snapshot refresh and
one-hour freshness were not tested. [EV-FLOW-01, EV-COLD-01]

#### Architecture level 1 — verified system flow

```mermaid
flowchart LR
  feeds["RSS / Atom feeds"] --> collector["Collector"]
  collector -->|"article text for classification"| classifier["Classification service"]
  classifier -->|"topic result returned to collector"| collector
  collector --> articles[("MongoDB articles")]
  articles --> snapshot["Ranker snapshot builder"]
  snapshot --> ranker["Recommendation ranker"]
  reader["AFTERLINE web reader"] --> api["Reader API"]
  api -->|"profile, method, and window"| ranker
  ranker -->|"ordered article IDs"| api
  api -->|"fetch article records in rank order"| articles
  articles -->|"article records"| api
  api --> reader
```

The collector stores articles and the classifier's result. The snapshot builder
and ranker use article content, while the reader API returns the ranked stories
to the web reader. The diagram shows the implemented code path; it does not
claim that a newly collected story reaches the reader within one hour.
[EV-FLOW-01, EV-DEMO-02]

#### Architecture level 2 — one-level expansion

```mermaid
flowchart LR
  subgraph collection["Collection and separate classification"]
    feeds["RSS / Atom feeds"] --> collect["Collect, clean, and enrich"]
    collect --> classify_request["Send title, summary, and body"]
    classify_request --> classifier["Supervised classifier"]
    classifier --> classify_result["Return topic, confidence, and model version"]
    classify_result --> store_article["Store article and available labels"]
  end

  store_article --> mongo[("MongoDB articles")]
  mongo --> project["Read bounded article fields"]
  project --> clean["Clean text and check language"]
  clean --> tfidf["Weighted word features"]
  tfidf --> svd["SVD compact features"]
  svd --> neural["Neural representation"]
  neural --> groups["Eight MiniBatchKMeans story groups"]
  tfidf --> index["Snapshot index"]
  svd --> index
  neural --> index
  groups --> index

  profile["Browser-local likes, dislikes, and viewed IDs"] --> api["Reader API"]
  api --> choose{"Likes present?"}
  api --> method["Requested method: TF-IDF, SVD, or neural"]
  index --> personalized["Build content profile and rank"]
  method --> personalized
  choose -->|"yes"| personalized
  index --> no_likes["No likes: newest verified stories in selected window"]
  choose -->|"no"| no_likes
  personalized --> rank["Ordered recommendation results"]
  no_likes --> rank
  rank -->|"ordered article IDs"| api
  api -->|"fetch story records in rank order"| mongo
  mongo --> api
  api --> reader["Fresh, Yesterday, or Archive in AFTERLINE"]
```

The snapshot uses bounded article fields, cleans text, builds word features,
reduces them with SVD, and learns neural features without topic labels. It also
fits eight content groups. With likes, the ranker builds a content profile; with
no likes, it uses the newest verified stories for the selected window. The
reader profile is browser-local in the tested path, not a tested Google account.
[EV-FLOW-01, EV-COLD-01, EV-MODEL-01, EV-DEMO-01, EV-DEMO-02]

**Important boundary:** classifier topic fields are not ranker inputs. The
returning-reader demo also received articles without a classification status,
so successful classification is not required for recommendation. [EV-FLOW-01]

### 5. Concepts in plain English

- **Content-based recommendation:** compare a reader's chosen stories with
  other articles by their content. This project uses the mean vector of liked
  articles as a positive profile; dislikes apply a separate penalty.
- **TF-IDF:** a word-feature method that gives more weight to distinctive
  words.
- **SVD:** Singular Value Decomposition, a method that reduces a large feature
  list to fewer values.
- **Neural representation:** a denoising autoencoder learns a compact
  representation by rebuilding its input after noise is added during training.
- **Cosine similarity:** a comparison of the direction of two vectors. The
  ranker uses it to compare article features with the reader profile.
- **User cold start:** a new reader has no likes yet. The tested starting path
  is recent, date-verified news; it is not measured as useful.
- **Item cold start:** an article outside the loaded snapshot cannot be
  transformed and inserted by the request path. That case is unsupported in
  the reviewed implementation.
- **Support:** the share of baskets that contain a rule's items.
- **Confidence:** for a rule "if A, then B," the share of A-baskets that also
  contain B.
- **Lift:** the rule's confidence divided by B's support. Lift above one means
  A and B appear together more often than independent occurrence would
  predict.

These are different kinds of evidence. A classifier score measures labelled
topic prediction; a reconstruction loss measures feature reconstruction;
clustering scores measure group structure; ranking measures compare ordered
stories with relevance judgements. They must not be combined or substituted
for one another. [EV-CLASSIFIER-01, EV-MODEL-01, EV-POC-03, EV-EVAL-01]

### 6. Implementation and code references

| Component | Implementation evidence |
| --- | --- |
| Collector and classifier call | [`collector/internal/processor/processor.go`](../collector/internal/processor/processor.go); [`ml/classifier/app/api.py`](../ml/classifier/app/api.py) |
| Snapshot input and article features | [`ml/src/newsrec/data.py`](../ml/src/newsrec/data.py); [`ml/src/newsrec/model.py`](../ml/src/newsrec/model.py) |
| Ranking and no-history path | [`ml/src/newsrec/index.py`](../ml/src/newsrec/index.py); [`ml/src/newsrec/api.py`](../ml/src/newsrec/api.py) |
| Reader server and article lookup | [`server/src/newsbot_server/core/ranker.py`](../server/src/newsbot_server/core/ranker.py); [`server/src/newsbot_server/core/articles.py`](../server/src/newsbot_server/core/articles.py) |
| Browser profile and requests | [`frontend/src/reader/store.ts`](../frontend/src/reader/store.ts); [`frontend/src/reader/normalise.ts`](../frontend/src/reader/normalise.ts) |
| Evaluation formulas | [`ml/src/newsrec/evaluate.py`](../ml/src/newsrec/evaluate.py); [`submission/evidence/simulated/simulate_eval.py`](evidence/simulated/simulate_eval.py); [`submission/evidence/human/owner_eval.py`](evidence/human/owner_eval.py) |

The classifier's saved test is against AI-generated labels, not human-validated
labels. It is not a ranking result and does not prove that the deployed model
is the exact model from the previous semester. [EV-CLASSIFIER-01, EV-ORIGIN-01]

### 7. Reproducible local demo

The saved demo used snapshot `demo-20261210T074758Z` and a local app at
`http://127.0.0.1:8090/`. It used no real reader account or customer history.
Use a local database only. Do not run these steps against production.
[EV-HEALTH-01, EV-DEMO-01, EV-DEMO-02, EV-DEMO-03]

1. Start the local app by following [`README.md`](../README.md) and
   [`run.sh`](../run.sh). Startup was not rerun in the evidence session.
2. Open the reader in a new isolated browser context. Confirm that there are no
   `afterline:` local-storage keys. The Fresh page should show "Latest news"
   and zero likes.
3. Choose three stories in "Choose interests" and press "Add 3 interests."
   Confirm that the page changes to "For you." Reload and confirm the three
   likes remain. This checks browser-local persistence only.
4. To reproduce the saved API probe from the repository root, use the same
   snapshot's three test story IDs:

   ```sh
   NEWS_ENV_FILE=/nonexistent-submission-no-settings ml/.venv/bin/python -B submission/evidence/verify_local.py --liked \
     01a25ee9-c10b-7415-af6d-dfe991495fee \
     01a25ee9-ca2d-7767-9fff-da922ebfd026 \
     01a25ee9-6f32-75e6-8e7e-491c0be6a353
   ```

5. Check the saved outcomes in
   [`local-demo.json`](evidence/logs/local-demo.json) and
   [`browser-session.json`](evidence/logs/browser-session.json). The IDs are
   tied to the saved snapshot. If it has changed, make new explicit choices
   and record a new run instead of silently reusing the old result.

The saved run passed six API scenarios and four readiness checks. It returned
25 stories for each Fresh ranker case and 10 for Yesterday. The focused test
results are 44 ranker tests, 85 server tests, 41 front-end tests, and two
collector packages. The full repository suite, production integration, live
sign-in, and performance benchmarks were not run. [EV-HEALTH-01, EV-DEMO-03,
EV-TEST-01]

Configuration names used by the app include `NEWSML_MODEL_DIR`,
`NEWSML_API_KEY`, `NEWSREC_MODEL_DIR`, `NEWS_RECOMMENDER_API_KEY`,
`NEWS_AUTH_ENABLED`, `NEWS_PUBLIC_URL`, `NEWS_STATIC_DIR`, `NEWS_MONGO_URI`,
`NEWS_MONGO_DATABASE`, and `NEWS_ENV_FILE`. This report contains no secret
values. [EV-TEST-01]

### 8. Evaluation setup

#### Simulated-reader study

The study used the same saved snapshot and Fresh window for every method. Each
of 20 synthetic readers had three likes selected by a fixed title-keyword rule.
TF-IDF, SVD, and neural each returned a top-five list; a no-likes list was
scored once because it was shared. The four lists were pooled, deduplicated,
shuffled without method names, and graded on a 0/1/2 scale. This produced 332
graded reader-story pairs. Copilot wrote the 20 reader profiles and then graded
the lists; this was not feedback from real readers. In an earlier check, its
grades exactly matched the owner's on 8 of 20 cases. The synthetic study is
illustrative, and the keyword selection may favour word-matching methods.
[EV-SIM-01]

#### Owner review

The owner selected up to eight recent candidate stories per interest using
fixed keyword rules, chose which stories he would like, and compared the same
three rankers with a shared no-likes list. He graded 84 shuffled
interest-story pairs from the headline and source, without seeing the method
names. He is one team member and the system owner; he chose the likes, knows
the system, and had seen the TF-IDF page before. This is a single-reader check,
not independent multi-reader evidence. [EV-HUMAN-01]

#### Ranking measures

**K** is the number of top results checked. Both studies use K=5.

- **Precision@5 (P@5):** number of grade-2 stories in the first five, divided
  by five.
- **Pooled NDCG@5:** a ranking measure that rewards relevant stories higher in
  the list. It uses graded gain `2^grade - 1`, discounts lower positions, and
  compares the top five with the ideal ordering of that profile's complete
  judged pool. This is not a full-catalogue relevance score.
- **Recall@5:** unavailable, because neither study judged the full set of
  relevant stories for each profile.
- **95% interval:** only the simulated-reader study computed bootstrap
  intervals, by resampling readers. The one-owner study has no interval.

#### Association-rule measures

Each basket is a reader or interest profile. Its items are the unsupervised
story groups of stories given grade 2. A rule is kept when support is at least
0.10, confidence is at least 0.5, and lift is greater than 1. The simulated
study and owner review use exact pair counting, not the FP-Growth library. The
offline article-basket proof separately uses FP-Growth. [EV-SIM-02,
EV-HUMAN-02, EV-POC-06]

### 9. Results

#### Simulated-reader study (20 readers)

Values below come from the single saved study record. P@5 and NDCG@5 are
computed against its synthetic grades; they are not human reader scores.
Intervals are the saved 95% bootstrap intervals over readers.
[EV-SIM-01]

| Method | P@5 | P@5 95% interval | Pooled NDCG@5 | NDCG@5 95% interval |
| --- | ---: | ---: | ---: | ---: |
| TF-IDF | 0.7400 | 0.6000–0.8700 | 0.8429 | 0.7478–0.9232 |
| SVD | 0.7500 | 0.6100–0.8800 | 0.8796 | 0.7966–0.9510 |
| Neural | 0.6800 | 0.5200–0.8300 | 0.7425 | 0.5948–0.8723 |
| No likes (cold start) | 0.0200 | 0.0000–0.0500 | 0.0351 | 0.0081–0.0690 |

TF-IDF and SVD were close: their paired NDCG difference interval crosses zero.
SVD's paired difference from neural is above zero in the saved interval;
TF-IDF's difference from neural crosses zero. The low no-likes score is for
these synthetic reader interests and this snapshot only. [EV-SIM-01]

#### Owner review (1 reader, 5 interests)

These values come from the owner's headline-and-source grades, not from the
simulated study. No confidence intervals were computed. [EV-HUMAN-01]

| Method | P@5 | Pooled NDCG@5 |
| --- | ---: | ---: |
| TF-IDF | 0.7200 | 0.7755 |
| SVD | 0.6000 | 0.6196 |
| Neural | 0.6800 | 0.7300 |
| No likes (cold start) | 0.0800 | 0.0882 |

The owner's result favours a liked profile over the no-likes list for most
interests, but it does not establish a general winner. TF-IDF beat SVD on three
interests and lost to neural on three, with one tie. Its average lead over
neural comes from politics. In technology, neural was strongest; in quantum
computing and machine learning, SVD was strongest. Only five interests were
graded, and one person selected the likes and judged the results. [EV-HUMAN-01]

#### Support, confidence, and lift

The thresholds were support ≥ 0.10, confidence ≥ 0.5, and lift > 1 in both
studies. Rule IDs such as `2 → 6` are internal story-group numbers, not
meaningful topic names. [EV-SIM-02, EV-HUMAN-02]

| Study and rule | Support | Confidence | Lift | Baskets containing both |
| --- | ---: | ---: | ---: | ---: |
| Simulated-reader study, `2 → 6` | 0.15 | 1.0000 | 2.5000 | 3 of 20 |
| Simulated-reader study, `6 → 1` | 0.20 | 0.5000 | 1.1111 | 4 of 20 |
| Owner review, `2 → 4` | 0.20 | 1.0000 | 5.0000 | 1 of 5 |
| Owner review, `5 → 6` | 0.60 | 1.0000 | 1.6667 | 3 of 5 |

The higher lift in the owner review rests on one basket. These results show
how the measures are calculated; they do not prove that a rule is useful or
stable. The rule studies are separate and must not be pooled. [EV-SIM-02,
EV-HUMAN-02]

#### Other recorded measures

The saved classifier evaluation is a supervised test against AI-generated
labels, not human labels and not ranking quality. Neural reconstruction loss
measures how closely feature values were rebuilt, not whether a story was
useful. Offline cluster and event-group metrics describe structure, not reader
relevance. Those values are not compared with P@5 or NDCG@5. [EV-CLASSIFIER-01,
EV-MODEL-01, EV-POC-03, EV-POC-05]

### 10. Approach choice

The evidence does not establish a best ranker. TF-IDF is the current service
default and a useful baseline because its word matching is easy to inspect.
That is an engineering choice, not a measured win. Content-based profiles
work without a large table of other readers' feedback, which fits the tested
new-reader and returning-reader flows. SVD and neural representations remain
available alternatives, not proven upgrades. [EV-CHOICE-01, EV-DEMO-01,
EV-DEMO-02]

Both relevance studies put liked-based recommendations above the no-likes list
on average, but they have different graders and very small samples. The
simulated study favoured SVD over neural, while the owner's study put neural
above SVD on average. The correct conclusion is that more independent reader
judgements are needed, not that one method won. [EV-SIM-01, EV-HUMAN-01,
EV-CHOICE-01]

### 11. Limitations

1. **Small and non-independent relevance samples.** One person graded five
   interests. The simulated readers were written and graded by one AI
   assistant. Neither represents a broad reader group. [EV-SIM-01,
   EV-HUMAN-01]
2. **No full relevant set.** Recall@5 is unavailable. Pooled NDCG uses only the
   judged retrieved pool, not the whole catalogue. [EV-EVAL-01, EV-SIM-01,
   EV-HUMAN-01]
3. **Snapshot-bound evidence.** Both studies used one snapshot and one Fresh
   window. Automatic updates and the one-hour freshness target were not
   measured. [EV-SIM-01, EV-HUMAN-01, EV-COLD-01]
4. **No current general ranking benchmark.** The current evaluator has no
   frozen human-labelled cases. Earlier ranking artifacts are missing, so
   earlier values stay documentation-only. [EV-EVAL-01, EV-HISTORY-01]
5. **Account and item limits.** Google sign-in was not tested. The tested
   reader profile is browser-local. New articles outside the snapshot are not
   inserted by the request path. [EV-DEMO-02, EV-COLD-01]
6. **Rule usefulness is unknown.** The basket studies are small, illustrative
   examples. The offline rule and event-group usefulness reviews are still
   pending. [EV-SIM-02, EV-HUMAN-02, EV-POC-05, EV-POC-06]
7. **Testing scope is limited.** Focused tests passed, but the full repository
   suite, production integration, live sign-in, and performance benchmarks
   were not run. [EV-TEST-01]

### 12. Conclusion

The project demonstrates a working content-based news reader with a no-history
starting path and three available ranking representations. Its implementation
connects unsupervised article representations and grouping with
recommendation, while keeping the earlier supervised classifier separate.
Local tests and two small, separate relevance studies provide useful evidence
about operation and evaluation methods. They do not prove a general quality
winner. Independent reader feedback, broader relevance labels, and measured
snapshot freshness remain needed before stronger claims can be made.
[EV-FLOW-01, EV-DEMO-01, EV-DEMO-02, EV-TEST-01, EV-CHOICE-01]

### References

1. Syllabus image supplied by the team (course syllabus).
2. News recommender source: [`ml/src/newsrec/`](../ml/src/newsrec/).
3. Collector classification path:
   [`collector/internal/processor/processor.go`](../collector/internal/processor/processor.go)
   and [`ml/classifier/app/api.py`](../ml/classifier/app/api.py).
4. Reader and server:
   [`frontend/src/reader/`](../frontend/src/reader/) and
   [`server/src/newsbot_server/core/`](../server/src/newsbot_server/core/).
5. Phase 1 evidence and numeric results:
   [`evidence/evidence.md`](evidence/evidence.md) and
   [`evidence/metrics.json`](evidence/metrics.json).
6. Earlier recommender studies and limits:
   [`docs/project/recommender-results.md`](../docs/project/recommender-results.md).
7. Local startup and setup:
   [`README.md`](../README.md).

## Part B — Project presentation

### Slide 01 — Personalised News Recommendation

**Takeaway:** A reader's chosen stories can shape a news feed, while a new
reader still gets a starting feed.

**On-slide copy:**

- Personalised News Recommendation with Cold-Start Support
- Unsupervised Machine Learning and Recommendation Systems
- UX25CS631B · RR-GL-Batch1
- Mohamed Riaz · Aravapalli Naga Venkata Sai Anudeep

**Evidence:** EV-ORIGIN-01.

**Visual:** None.

**Speaker notes:** Introduce the team and the project. Explain that this
submission separates the earlier classifier from the current recommender.

**Build instruction:** Use a clean title slide. Keep all team and course text
editable.

### Slide 02 — The reader problem

**Takeaway:** The reader needs both a personalised path and a no-history path.

**On-slide copy:**

- Too many stories; limited reading time.
- Likes give the ranker a starting profile.
- No likes? Start with recent, date-verified news.
- This is content-based recommendation, not collaboration between readers.

**Evidence:** EV-DEMO-01, EV-DEMO-02, EV-COLD-01.

**Visual:** Simple two-path graphic: `Reader has likes → ranked feed`;
`No likes → newest verified news`.

**Speaker notes:** A new reader can use the feed before providing feedback.
The demo confirms the path works, not that every result is useful.

**Build instruction:** Use two large, readable paths and one short caption.

### Slide 03 — What belongs to which semester?

**Takeaway:** The earlier supervised classifier and this semester's
recommendation work are different parts.

**On-slide copy:**

- Earlier project: supervised news classification.
- This semester: content-based ranking, article representations, and a
  no-history path.
- Classifier topics are stored but do not drive current ranking.
- No collaborative or popularity model is claimed.

**Evidence:** EV-ORIGIN-01, EV-FLOW-01, EV-SYLLABUS-01.

**Visual:** Two-column comparison, "Earlier classifier" and "Current
recommender"; no causal arrow between classifier labels and ranker.

**Speaker notes:** The owner reports that Mohamed built a news classifier last
semester. The reviewed code confirms that the current ranker does not use its
topic labels. Do not describe the classifier as the ranker's input.

**Build instruction:** Make the separation visible; do not imply the old
classifier is a recommender component.

### Slide 04 — Syllabus connection

**Takeaway:** The implementation connects to unsupervised learning and
recommendation, but not every syllabus method was used.

**On-slide copy:**

- Unsupervised: SVD, neural article features, MiniBatchKMeans groups.
- Recommendation: content-based ranking with TF-IDF, SVD, or neural features.
- Association rules: offline examples with support, confidence, and lift.
- Not established: PCA, t-SNE, Apriori, popularity, collaborative filtering.

**Evidence:** EV-SYLLABUS-01, EV-MODEL-01, EV-POC-03, EV-POC-05, EV-POC-06.

**Visual:** A three-part map: "Unsupervised methods", "Recommendation",
"Association rules", with used/not-established labels.

**Speaker notes:** The syllabus names are copied exactly in the report. An
offline experiment is not the same as a live reader feature. FP-Growth was
used in the offline article-basket proof; the small study rules use exact pair
counting.

**Build instruction:** Keep "not established" visually distinct from "used."

### Slide 05 — Architecture: the whole system

**Takeaway:** News flows through collection and a snapshot into a ranker; the
classifier is a separate side service.

**On-slide copy:**

- Feeds → collector → MongoDB → ranker snapshot → recommendation ranker
- Reader → API → ranker → ranked stories → reader
- Classifier labels return to the collector; they are not ranker inputs.
- One-hour freshness was not tested.

**Evidence:** EV-FLOW-01, EV-COLD-01.

**Visual:** Architecture level 1 Mermaid diagram in Part A.

**Speaker notes:** The diagram reflects the reviewed source paths. It does not
claim an end-to-end live-ingestion timing result.

**Build instruction:** Render the top-level diagram as a wide horizontal
flow. Keep the classifier branch separate from the ranker.

### Slide 06 — Architecture: one level deeper

**Takeaway:** The ranker turns article content and reader likes into ordered
article IDs.

**On-slide copy:**

- Article text → word features → SVD and neural representations → story groups
- Likes form a content profile; dislikes apply a penalty.
- No likes → newest verified stories for the selected window.
- The reader API fetches story records in rank order.

**Evidence:** EV-FLOW-01, EV-COLD-01, EV-MODEL-01.

**Visual:** Architecture level 2 Mermaid diagram in Part A.

**Speaker notes:** SVD reduces the feature size. The neural representation
learns to rebuild its input. Story groups are unsupervised. Articles outside
the loaded snapshot cannot be added by the request path.

**Build instruction:** Use the expanded diagram as one view only. Do not add a
third architecture level.

### Slide 07 — Personalisation and cold start

**Takeaway:** The same reader can start with no likes and then move to a feed
based on chosen stories.

**On-slide copy:**

- No history: Fresh starts with newest verified news.
- Choose stories: the reader profile gains likes.
- Returning browser: likes remain after reload.
- Outside the snapshot: item cold start is not supported.

**Evidence:** EV-DEMO-01, EV-DEMO-02, EV-COLD-01.

**Visual:** Two real screenshots: `fresh-empty-history.png` and a cropped or
blurred `for-you-three-interests.png`.

**Speaker notes:** The test used an isolated new browser context, then three
chosen stories. Persistence was in browser storage, not a tested Google
account. The second screenshot contains a publisher's photo; use only a
cropped or blurred derivative.

**Build instruction:** Crop or blur the publisher photo in the For-you
screenshot. Do not alter the evidence original.

### Slide 08 — Simulated-reader study

**Takeaway:** The study shows how ranking metrics behave on synthetic readers;
it does not establish real-reader quality.

**On-slide copy:**

- Simulated-reader study · 20 readers · K=5
- TF-IDF and SVD were close.
- Neural scored lower in this study.
- The no-likes list scored near zero.
- Recall@5 unavailable: the full relevant set was not judged.

**Evidence:** EV-SIM-01; metric references `SIM-P5` and `SIM-NDCG5`.

**Visual:** Two coordinated charts generated from `metrics.json`: P@5 and
pooled NDCG@5 for TF-IDF, SVD, neural, and no likes. Label both charts
"Simulated-reader study (20 readers)." Show the saved 95% intervals.

**Speaker notes:** Copilot wrote the 20 synthetic reader profiles and then
graded the recommendations. This was not real reader feedback. In an earlier
check, its grades exactly matched the owner's on 8 of 20 cases. The samples
are small, and the keyword-based likes may favour word-matching methods. Read
the chart as an illustration, not proof of the best model.

**Build instruction:** Keep this study's chart separate from the owner-review
chart. Do not combine their values or intervals.

### Slide 09 — Owner review

**Takeaway:** One owner's grades favour personalised lists, but they do not
choose a general winner.

**On-slide copy:**

- Owner review · 1 reader · 5 interests · K=5
- TF-IDF had the highest average scores.
- Results changed by interest; paired wins were mixed.
- No general winner is established.

**Evidence:** EV-HUMAN-01; metric references `OWNER-P5` and `OWNER-NDCG5`.

**Visual:** Separate P@5 and pooled NDCG@5 charts for TF-IDF, SVD, neural, and
no likes. Label "Owner review (1 reader, 5 interests)." Do not add confidence
intervals.

**Speaker notes:** The owner chose the likes and graded headline and source.
He knew the system and had seen the TF-IDF page. TF-IDF beat SVD on three
interests and lost to neural on three, with one tie. The mean lead over neural
comes from politics. The results are not independent or broad.

**Build instruction:** Use the same axis labels as Slide 08 but keep the
charts and study labels separate.

### Slide 10 — Measure what matters to the reader

**Takeaway:** Judge useful news and its order first; check browsing groups separately.

**On-slide copy:**

- Precision@5: How many of the first five would you read? Grade-2 stories / 5; grade 2 = want to read.
- Pooled nDCG@5: Do useful stories appear first? Grades 0/1/2, compared with the best order in the judged pool.
- Silhouette: Are article groups separated? Supports browsing; it does not prove the groups are useful.
- Stability (ARI): Adjusted Rand Index checks whether groups stay consistent across runs and rebuilds.
- Feedback benefit: Compare both scores with and without likes, using the same articles and dates.
- Why @5? Our saved studies judged five results. Not a serving limit or a proven best cutoff.
- Rules: Support, confidence and lift are not live-ranking measures. Recall: the full relevant set is unjudged.
- Other tasks: Classifier scores and reconstruction loss do not measure reader relevance. WCSS only checks compactness.

**Evidence:** EV-SIM-01, EV-HUMAN-01, EV-POC-03, EV-EVAL-01, EV-FLOW-01.

**Visual:** Four editable cards. Put Precision@5 and pooled nDCG@5 under
"Reader quality", and silhouette and stability under "Supporting group checks".
Below them, explain the feedback comparison, the five-result cutoff, and why
other scores are not headline measures here.

**Speaker notes:** Start with the reader's question: would I read these stories, and are the most useful ones near the top?
Precision@5 counts grade-2 results among the first five, divided by five. Three grade-2 stories gives 0.60. It is not classification accuracy.
In the owner review, 2 means want to read, 1 means maybe, and 0 means not for me. The simulated study uses its own interest-relevance rubric. Keep the studies and their graders separate.
nDCG means normalised discounted cumulative gain. It rewards useful stories near the top, using gain 2^grade - 1 and a logarithmic position discount. Its ideal order comes from the full judged pool for that profile, not the whole article collection.
Five is the saved evaluation cutoff, not a number learned by the model, not the page size, and not a proven optimum. No recorded experiment shows five is better than ten. Precision@10 and nDCG@10 need ten retrieved results per method, additional blind grades, and a new scoring run; do not rename the saved scores.
The feedback comparison uses the same article set and date window, once with likes and once without. This checks the benefit of the supplied profile. It does not show improvement after every additional like or over repeated visits.
MiniBatch K-Means groups support archive browsing and interest selection. They do not replace the liked-story similarity score or the newest-first Fresh path.
Silhouette checks separation in the saved feature space. Adjusted Rand Index, or ARI, checks grouping agreement across seeded runs and rebuilt article sets. Neither is accuracy against human topic labels or proof that a browsing group is useful.
The offline clustering comparison used eight groups, three saved article sets and ten random seeds. Full K-Means improved seed agreement, but rebuilt-group ARI was about 0.362 against a minimum of 0.80, so that requirement was not met. The rebuild also changes the neural representations; it does not isolate clustering alone.
Support, confidence and lift describe the separate basket-rule experiments. The current live ranker does not use those rules, so strong rule scores cannot establish feed quality.
Recall needs the complete relevant set, which was not judged. Classification accuracy and F1 score judge predicted labels; autoencoder reconstruction loss judges rebuilt features, not reader usefulness.
WCSS means within-cluster sum of squares. It checks compactness, but does not replace separation or stability, and should not be read as a ranking score.
These are not the only measures that could matter to news. Freshness, variety, repeated coverage and response time also matter, but this submission has no measured results for them. Do not invent values or treat software test counts as reader-quality evidence.

**Build instruction:** Keep reader-quality measures visually stronger than the
supporting group checks. Explain excluded measures without showing their old
rule table. Keep detailed formulas and limits in the notes.

### Slide 11 — Final summary

**Takeaway:** A working news reader, a clear feedback loop, and evidence with known limits.

**On-slide copy:**

- Working reader: No likes starts with newest verified news; chosen stories enable content-based recommendations.
- Feedback loop: Likes → average content profile → re-rank the next feed by similarity.
- Fixed features: Likes change the reader profile, not the trained model weights; dislikes apply a separate penalty.
- Reader evidence: Likes-based lists scored higher on average in both small studies. No overall model winner.
- Group evidence: Full K-Means was steadier across starts; rebuilt groups missed the stability target.

**Evidence:** EV-DEMO-01, EV-DEMO-02, EV-FLOW-01, EV-SIM-01, EV-HUMAN-01, EV-POC-03.

**Visual:** Five editable rows. Make the feedback row a clear left-to-right
sequence. Do not repeat the model-comparison charts from slides 8 and 9.

**Speaker notes:** Slides 6 and 7 already cover cold start, so do not repeat their full walkthrough here. With no likes, Fresh and Yesterday use recency; archive exploration uses representative stories from the article groups.
Choosing interests adds selected article IDs to the liked list. The browser sends likes, dislikes and viewed IDs in the next recommendation request. In the tested path, this profile is browser-local and specific to the snapshot, not an account-based learned history.
The ranker averages the liked articles' feature vectors, normalises the profile, and ranks by cosine similarity, which compares vector directions. Dislikes subtract 0.2 times similarity to their separate average profile. Previously seen and selected story groups are excluded.
An ordinary like marks the current feed for an update. The reader chooses Update for your new choices; the interest picker opens a new selection after submission. Do not claim that every like instantly reshuffles the page.
This changes the reader profile used against saved article features. It does not retrain the autoencoder or learn from other readers. A changed list is not proof of an improved list; relevance grades and the ranking measures are needed.
Keep the simulated-reader study separate from the owner review. Both favoured supplied likes over the no-likes list on average, but the samples are small, and method order changed across studies and interests.
The clustering result is from the separate saved offline comparison, not a newly run live-reader test. Better agreement across seeds did not solve instability after a rebuild.
The earlier supervised classifier remains separate from the current ranking logic. Local software checks show tested paths operated, not production readiness or broad reader usefulness.

**Build instruction:** Summarise what was built, how feedback enters ranking,
and what the saved studies show. Keep all model-win claims qualified.

### Slide 12 — Future improvements

**Takeaway:** Next steps target gaps in the evidence and the reader experience.

**On-slide copy:**

- Independent readers: Collect blind relevance grades from more people; keep human and simulated results separate.
- Feedback over time: Check useful unseen stories after more likes, using Precision@5 and nDCG@5 across visits.
- Wider ranking checks: Repeat across dates and interests; add @10 only after retrieving and grading ten results.
- Steadier groups: Improve rebuild consistency and have readers judge whether the browsing groups make sense.
- New articles: Automate article-set updates and measure collection-to-recommendation time; freshness is not yet measured.

**Evidence:** EV-EVAL-01, EV-SIM-01, EV-HUMAN-01, EV-POC-03, EV-COLD-01.

**Visual:** Five editable next-step rows, with no fabricated progress bars or
future performance numbers.

**Speaker notes:** These are proposed next steps, not completed features, approved dates, new pass marks or promised gains.
Recruit readers who did not build the system. Keep their model-blind grades separate from simulated grades and do not tune on sealed acceptance cases.
To test feedback over time, grade new unseen recommendations across repeated visits. Do not count the newly liked input stories as successful recommendations, and do not treat a larger like count as proof of better quality.
Repeat comparisons across saved article sets, dates and interests. Keep the same candidates and date window across methods within each comparison.
Ten is an additional review depth, not a replacement name for the saved five-result scores. Retrieve and judge the additional stories before reporting @10.
Group work should address the failed rebuild-stability check and add reader judgements of whether groups are meaningful. A higher silhouette or ARI alone would not prove useful topics.
Automatic article updates and measured freshness remain open. Track elapsed time from collection until a new story can be recommended; do not claim the existing one-hour target was met.
Variety, repeated coverage and response time can become further checks when their reader goals and measurement setup are agreed. Do not add a new algorithm just to add a syllabus name.

**Build instruction:** Keep the next steps concrete, concise and editable.
Do not rebuild the report or overwrite the owner's slides 1–9 for this update.

### Slide 13 — Our measured scores

**Takeaway:** Saved ranking scores and separate group checks, using slide 10's measures.

**On-slide copy:**

- Owner review (1 reader, 5 interests)
- Simulated-reader study (20 readers)
- Separate offline grouping trial
- Mean-score ranges across three saved sets; eight groups and ten seeds.
- With likes vs no likes: compare rows within each study; do not combine the two studies.
- No overall winner. Improvement across repeated visits is not measured.

**Evidence:** EV-HUMAN-01, EV-SIM-01, EV-POC-03; saved scores, not a new experiment.

**Visual:** Two separate editable ranking tables, each with TF-IDF, SVD, neural
and no-likes rows. Columns are Precision@5 and pooled nDCG@5. Below them, show
the silhouette and seed-stability ARI ranges for MiniBatch K-Means and the full
K-Means trial. Beside that table, show full K-Means rebuild ARI against its
unchanged minimum and mark it NOT MET.

**Speaker notes:** This slide reports the saved measurements for slide 10, not new experiments or one combined model score.
The owner review is one reader's average across five interests. Its model rows use the chosen likes; no likes is the shared recency-based comparison. No confidence intervals were computed for this review.
The simulated-reader study has its own graders and sample, disclosed on slide 8. The means here stay separate from the owner review; saved 95% bootstrap intervals remain in the report and numeric record.
Both ranking tables use the same five-result cutoff and pooled nDCG definition as slides 8 to 10. Compare with-likes and no-likes rows within a study, not between different graders.
Neural means the denoising-autoencoder representation. SVD means Singular Value Decomposition; TF-IDF means Term Frequency-Inverse Document Frequency. These are three content representations used by the same ranker.
The grouping comparison uses three older saved article sets, not the current snapshot used by the reader studies. MiniBatch K-Means is the current grouping method; full K-Means was a separate offline candidate, not an adopted upgrade.
Each grouping range is the minimum and maximum of the saved per-set means across the three article sets. It is not a confidence interval, an average across pooled articles, or a recommendation-quality score.
Silhouette checks feature-space separation. Seed ARI means Adjusted Rand Index agreement across random starts. Rebuild ARI checks the shared articles across two separately trained snapshots, so it also includes representation changes.
Full K-Means rebuild ARI was about 0.3622 against the required minimum of 0.80. That check was not met; do not label it a pass or turn ARI into a percentage of correctly classified articles.
Supplied likes scored higher on average in both small studies. That does not prove a general winner or improvement after each additional like, and it does not close V1 human acceptance.

**Build instruction:** Read every number directly from
`evidence/metrics.json`: the two study summaries and `offline_poc3_clustering`.
Show ranking means to four decimal places, grouping ranges to four decimals,
and the unchanged rebuild minimum to two decimals. Append this slide and its
notes without rewriting slides 1–12, their notes or the report.

## Part C — Shared build rules

### Visual asset map

| Asset ID | Source or data | Build use |
| --- | --- | --- |
| `ARCH-01` | Architecture level 1 Mermaid block above | One top-level system diagram. |
| `ARCH-02` | Architecture level 2 Mermaid block above | One expanded diagram. Do not create another level. |
| `DEMO-NEW` | `evidence/screenshots/fresh-empty-history.png` | Real new-reader capture. |
| `DEMO-FOR-YOU` | `evidence/screenshots/for-you-three-interests.png` | Crop or blur the publisher photo in a derivative; preserve the evidence original. |
| `SIM-RANKING` | `metrics.json`, simulated study summary | Separate P@5 and NDCG@5 charts with 95% intervals. |
| `OWNER-RANKING` | `metrics.json`, owner-review summary | Separate P@5 and NDCG@5 charts, without intervals. |
| `RULE-EXAMPLES` | `metrics.json`, each study's association-rule results | Report experiment only; not a headline measure of current live ranking. |
| `GROUP-CHECKS` | `metrics.json`, `offline_poc3_clustering` | Supporting grouping evidence; never a reader-relevance score. |
| `SCORE-SUMMARY` | Both study summaries and `offline_poc3_clustering` | Slide 13's editable score tables; keep studies and grouping evidence separate. |

### Metric reference map

All metric values belong to `evidence/metrics.json`. The report's result tables
show the values once. Slides should use the chart or table generated from the
referenced fields, not copy the same values into extra text.

| Reference | Source field |
| --- | --- |
| `SIM-P5` | Simulated study summary → each method → `precision_at_5` and `precision_at_5_ci95` |
| `SIM-NDCG5` | Simulated study summary → each method → `pooled_ndcg_at_5` and `pooled_ndcg_at_5_ci95` |
| `SIM-RULES` | Simulated study association rules → `kept_rules` |
| `OWNER-P5` | Owner review summary → each method → `precision_at_5` |
| `OWNER-NDCG5` | Owner review summary → each method → `pooled_ndcg_at_5` |
| `OWNER-RULES` | Owner review association rules → `kept_rules` |

Never pool the two studies, merge their confidence intervals, or call either
one multi-reader evidence. Do not turn unavailable values into zero. Current
general recommendation quality remains unavailable in the Phase 1 record.

### Consistency and disclosure rules

- In the report and presentation, call the synthetic study **"Simulated-reader
  study"**. The report method and Slide 08 speaker notes each disclose that an
  AI assistant wrote the synthetic readers and graded them, and state the
  earlier 8-of-20 agreement. Do not add that disclosure elsewhere in the
  presentation.
- Call the human study **"Owner review (1 reader, 5 interests)"**.
- Keep supervised classification, unsupervised representations, and ranking
  measures separate.
- Keep the classifier labels out of the recommender data-flow arrow.
- Keep rule studies illustrative; do not say that the app currently generates
  personalised association-rule suggestions.
- The 11 December presentation update changes slides 10–12 and their notes
  only. Keep the owner's slides 1–9 unchanged, including hidden slide 3.
  Run `ml/.venv/bin/python -B submission/build/build_submission.py --presentation-tail`
  to make this update without rebuilding the report or the rest of the deck.
- The later 11 December score-slide request appends slide 13 and its notes.
  Run `ml/.venv/bin/python -B submission/build/build_submission.py --score-slide`.
  Preserve slides 1–12 and hidden slide 3; do not rebuild the report.
- Do not claim a best model, Recall@5, a full-catalogue relevance score,
  production readiness, Google sign-in, or one-hour freshness.
- Preserve the original screenshots as evidence. Crop or blur the publisher
  photo only in a copy used for the PDF or slides.
- Keep the team names, course code, section, metric labels, chart values, and
  caveats consistent in both outputs.
- Save both Mermaid sources in `submission/build/` at Phase 3. Use an already
  available renderer; do not install a tool without approval. Record any
  renderer limitation rather than claiming the diagrams were rendered.

### Gaps that still affect the submission

- No multi-reader human ranking evaluation exists.
- Historical ranking source artifacts are absent and were not restored.
- Google sign-in and production integration were not tested.
- New-ingestion-to-recommendation timing and the one-hour target were not
  measured.
- The full repository test suite and performance benchmarks were not run.
- One screenshot needs its publisher photo cropped or blurred before use.
- The small association-rule examples do not establish rule usefulness.
