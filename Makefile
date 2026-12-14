# passplan task runner. On Windows without make, use scripts/dev.ps1 (same targets).
SYSML_IMAGE ?= passplan-sysml-validator:0.64.0

.PHONY: help model-image model-validate model-validate-verbose

help: ## List targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-24s %s\n",$$1,$$2}'

model-image: ## Build the SysML v2 validator image (OMG Pilot Implementation)
	docker build -t $(SYSML_IMAGE) tools/sysml

model-validate: model-image ## Validate all model/*.sysml files
	docker run --rm --read-only --tmpfs /tmp --network none -v "$(CURDIR)/model:/model:ro" $(SYSML_IMAGE)

model-validate-verbose: model-image ## Validate and print the Pilot's full output
	docker run --rm --read-only --tmpfs /tmp --network none -e SYSML_VALIDATE_VERBOSE=1 -v "$(CURDIR)/model:/model:ro" $(SYSML_IMAGE)
