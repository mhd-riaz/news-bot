# Submission status

- Phase: 3 and 4 complete. The owner approved the content in chat on 10 December 2026.
- Last completed step: built and checked the report, editable presentation and visual assets.
- Base Git commit reviewed: `4ad254dda04ddf6c833f6cd0c141354df78195a1`. The submission files are working-tree changes, not part of that commit.
- Starting working tree: clean.
- Material changes: `submission-content.md`, build scripts, Mermaid sources, final files, this status, and the SUB.1 roadmap row and log. No application code changed.
- Scope: local product checks, source review, saved-result audit and syllabus mapping.
- Evidence gaps: no multi-reader human evaluation (only one owner's grades); original historical ranking artifacts are missing and, by owner decision, not restored; live ingestion-to-ranking timing and Google sign-in are untested; the full repository test suite was not run; the PowerPoint was not visually rendered because no renderer was available.
- AI-simulated data: the ranking, cold-start and rule scores in `ai_simulated_evaluation` come from synthetic readers that the same AI wrote and graded. The full "AI-simulated" label and the `ai_simulated_evaluation` key stay in the repository. The PDF and PPT use the short label "Simulated-reader study" on headings and charts, and say once (report method section and one slide's notes) that an AI made the readers and grades, with the 8/20 caveat. They are not merged with real results.
- Next approval needed: none for the approved build.
- Approval rule: this file records progress. It does not grant approval.
- Outcome: ready with caveats. See the Phase 3 and 4 results below.

Team and course details come from the owner's submission request. They are not
claims inferred from Git authorship.

## Review files

- [Evidence and syllabus mapping](evidence/evidence.md)
- [Authoritative numeric record](evidence/metrics.json)
- [Report, slide content, and build rules](submission-content.md)
- [Real recommendation results](evidence/logs/local-demo.json)
- [Browser profile and request observations](evidence/logs/browser-session.json)
- [Record consistency checks](evidence/logs/record-verification.json)
- [AI-simulated study files](evidence/simulated/results.json): personas, rankings, blind pool, grades and script sit in the same folder.
- [Owner review files](evidence/human/results.json): candidates, likes, rankings, blind pool, grades and script sit in the same folder.
- Screenshots: [fresh-empty-history.png](evidence/screenshots/fresh-empty-history.png) and [for-you-three-interests.png](evidence/screenshots/for-you-three-interests.png).
- Final report: [project-report.pdf](final/project-report.pdf).
- Final presentation: [project-presentation.pptx](final/project-presentation.pptx).

## Important findings

- The no-history reader and returning browser reader work on the existing local snapshot.
- The current ranker uses article content, not classifier topic labels. Some returned articles have no classification status.
- Saved classifier, neural reconstruction and offline clustering results are not recommendation-quality scores.
- No current recommendation-quality winner is established. Earlier ranking values are documentation-only because their original files are absent.
- AI-simulated only (EV-SIM-01): TF-IDF and SVD scored about the same; both beat neural on pooled NDCG@5; the no-history list scored near zero. The AI judge agreed with the owner only 8 of 20 times in an earlier study, so this cannot pick a real winner.
- AI-simulated only (EV-SIM-02): two rules passed support, confidence and lift thresholds on 20 tiny baskets. They illustrate the metrics, not useful suggestions.
- Owner review only (EV-HUMAN-01): one team member graded blind top-5 lists for 5 interests. Every liked-based method scored far above the no-history list. TF-IDF had the highest means, but paired results are mixed and the order of SVD and neural is the reverse of the AI study, so no winner is established.
- Owner review only (EV-HUMAN-02): 12 rules passed on 5 baskets. The top rules rest on one basket, so they illustrate the metrics only.
- Offline event grouping and rule mining are not live-reader features. Multi-reader grading of them is pending.

## Resume rule

Phase 3 and 4 are authorized by `Approve content`. Do not change approved claims
or metrics during the build; if new evidence is required, reopen the relevant gate.

## Phase 2 approval record

- Evidence validation command: `ml/.venv/bin/python -B submission/evidence/verify_record.py`.
- Evidence and phase-state validation after drafting: 146 checks passed. The linked JSON records each check and source-file fingerprint.
- The isolated test browser context was closed. The screenshot page (http://127.0.0.1:8090) is still open with the three test likes in its local storage. Existing app services were left running.
- No commit was created. The reviewed commit is not presented as containing these new evidence files.
- The multi-reader ranking gap and the evaluator's `null` quality entries remain open. Evidence approval does not turn them into passed results.
- At the content gate, Phase 2 contained Markdown only. Phase 3 and 4 were later approved and completed.

## Phase 3 and 4 results

- Build command: `ml/.venv/bin/python -B submission/build/build_submission.py`.
- Build result: one 13-page PDF, one editable 12-slide PowerPoint with 12 speaker-note pages, and 12 visual assets.
- Final validation: `ml/.venv/bin/python -B submission/evidence/verify_record.py` passed 152 checks. `unzip -t submission/final/project-presentation.pptx` passed. The presentation XML contains 12 slides and 12 note pages; the repository-only evaluation key is absent.
- PDF review: checked all 13 page images in a contact sheet and inspected the diagrams, results pages, and redacted demo image at full size. The PDF uses page images, so its text is not searchable.
- Presentation review: package links, slide text, notes, counts, and embedded visuals passed the build checks. No PowerPoint renderer was available, so slide layout was not visually inspected.
- Diagrams: white backgrounds and boxes. Mermaid CLI was unavailable; equivalent local Matplotlib diagrams were built, and both Mermaid sources are saved.
- Verdict: ready with caveats. Do not treat the synthetic-reader study as human evidence or as proof of a winning recommender.
