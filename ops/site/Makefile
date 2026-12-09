# Public status site: build, checks and publication
site_release_dir ?= $(CURDIR)/.data/site-release
site_publish_prefix ?=
site_revision ?=
site_origin ?= https://gonka-dev.net
deploy_host ?=
deploy_user ?=

.PHONY: site-vendor site-js site-js-check site-host-requirements-check test-browser-devtools test-gateway-site-state test-production-network-browser test-site-snapshot-acceptance test-verify-network-observer verify-network-observer prepare-static-site publish-site-release publish-site-preview rollback-site-preview remove-site-release test-site-release-paths test-site-release-verifier test-site-publisher verify-site-release

site-vendor:
	@./scripts/install-site-vendor.sh

site-js:
	@./scripts/build-site-js.sh --write

site-js-check:
	@./scripts/build-site-js.sh --check

site-host-requirements-check:
	@node ./scripts/verify-devnet-hardware-profile.mjs devnet-hadware.json web/index.html

test-browser-devtools:
	@node --check ./scripts/capture-homepage-viewport.mjs
	@node ./scripts/test-chrome-devtools.mjs

test-gateway-site-state: site-vendor site-js-check test-browser-devtools test-production-network-browser test-site-snapshot-acceptance
	@node ./scripts/test-gateway-site-state.js

test-production-network-browser: site-vendor site-js
	@node ./scripts/test-production-network-browser.mjs

test-site-snapshot-acceptance: site-vendor site-js
	@node ./scripts/test-site-snapshot-acceptance.mjs

test-verify-network-observer:
	@node ./scripts/test-verify-network-observer.mjs

verify-network-observer:
	@node ./scripts/verify-network-observer.mjs --base-url "$(site_origin)"

prepare-static-site: site-vendor site-host-requirements-check
	@mkdir -p "$(site_release_dir)"
	@rsync -a --exclude src/ --exclude .gitignore web/ "$(site_release_dir)/"
	@install -m 0755 ../../install_inferenced.sh "$(site_release_dir)/install_inferenced.sh"
	@SITE_REVISION="$(site_revision)" ./scripts/render-site-revision.sh web/index.html "$(site_release_dir)/index.html"
	@./scripts/build-site-js.sh --output "$(site_release_dir)"
	@rm -f "$(site_release_dir)/config.js"
	@revision="$(site_revision)"; test -n "$$revision" || revision="$$(git rev-parse HEAD)"; ./scripts/render-site-build-info.sh "$(site_release_dir)" "$$revision"
	@test -s "$(site_release_dir)/index.html"
	@test -x "$(site_release_dir)/install_inferenced.sh"
	@test ! -e "$(site_release_dir)/config.js"

publish-site-release:
	@./scripts/site-release.sh publish "$(site_release_dir)" "$(site_publish_prefix)" "$(deploy_host)" "$(deploy_user)"

publish-site-preview:
	@GDC_SITE_PREVIEW_ENV_FILE="$${GDC_SITE_PREVIEW_ENV_FILE:-}" ./scripts/site-release.sh publish-preview "$(site_release_dir)" "$(site_publish_prefix)" "$(deploy_host)" "$(deploy_user)"

rollback-site-preview:
	@GDC_SITE_PREVIEW_ENV_FILE="$${GDC_SITE_PREVIEW_ENV_FILE:-}" ./scripts/site-release.sh rollback-preview '' "$(site_publish_prefix)" "$(deploy_host)" "$(deploy_user)"

remove-site-release:
	@./scripts/site-release.sh remove '' "$(site_publish_prefix)" "$(deploy_host)" "$(deploy_user)"

test-site-release-paths:
	@./scripts/test-site-release-paths.sh

test-site-release-verifier:
	@./scripts/test-site-release-verifier.sh

test-site-publisher:
	@./scripts/test-site-publisher.sh

verify-site-release:
	@test -d "$(site_release_dir)" || { echo 'run prepare-static-site first' >&2; exit 2; }
	@./scripts/verify-site-release.sh "$(site_release_dir)" "$(site_origin)"
