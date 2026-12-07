# Sure with the homelab's statement API (homelab_statements_*.rb): Sure's own cannot correct a statement.
# Built by .github/workflows/sure-image.yml as ghcr.io/aast12/homelab-sure:<TAG>.
#
# To move to another Sure release: change FROM, bump TAG, and set the same tag in
# k8s/apps/sure/kustomization.yaml (web, worker and backup).
FROM ghcr.io/we-promise/sure:0.7.7@sha256:028986bfc868cd3d3ba58a82b85aa741700ecf7d3a1da29e2592f3278c533913

COPY homelab_statements_controller.rb /rails/app/controllers/api/v1/
COPY homelab_statements_routes.rb /rails/config/initializers/
