PYTHON ?= .venv/bin/python
MODEL_PYTHON ?= data/question-matcher/venv/bin/python
MODEL ?= data/question-matcher/model
CLASSIFIER_DATA ?= tools/question_matcher/test.tsv bench/adversarial.tsv
FORMS ?= bench/golden_forms
REPORTS ?= bench/reports
JOBS ?=

.PHONY: bench

bench:
	@mkdir -p "$(REPORTS)"
	@$(PYTHON) bench/run_classifier.py \
		--model "$(MODEL)" \
		--python "$(MODEL_PYTHON)" \
		--data $(CLASSIFIER_DATA) \
		--out "$(REPORTS)/latest-classifier.json" & \
	p1=$$!; \
	$(PYTHON) bench/run_forms.py \
		--forms "$(FORMS)" \
		--out "$(REPORTS)/latest-forms.json" \
		$(if $(JOBS),--jobs "$(JOBS)") & \
	p2=$$!; \
	s1=0; s2=0; \
	wait $$p1 || s1=$$?; \
	wait $$p2 || s2=$$?; \
	if [ $$s1 -ne 0 ] || [ $$s2 -ne 0 ]; then exit 1; fi
