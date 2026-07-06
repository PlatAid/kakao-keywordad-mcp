#!/usr/bin/env bash
# Build & deploy the Kakao Keyword Ads MCP to Cloud Run.
#
# Set your project/region (or edit the defaults):
#   export GCP_PROJECT_ID=your-gcp-project
#   export REGION=asia-northeast3            # optional (Seoul)
#
# Secrets live in Secret Manager (NOT plaintext env). Create them once:
#   printf '%s' "<REST_API_KEY>"        | gcloud secrets create kakao-kw-rest-api-key    --data-file=- --replication-policy=automatic
#   printf '%s' "<BUSINESS_SECRET>"     | gcloud secrets create kakao-kw-business-secret --data-file=- --replication-policy=automatic
#   printf '%s' "<ENDPOINT_GATE_TOKEN>" | gcloud secrets create kakao-kw-access-token    --data-file=- --replication-policy=automatic
# and grant the Cloud Run runtime SA roles/secretmanager.secretAccessor on each.
# Rotate a value: `gcloud secrets versions add <name> --data-file=-`.
#
# Auth: no Google Workspace OAuth by default. The Kakao business token (via
# /auth/kakao/login) handles data auth. NOTE: /mcp is deployed OPEN so remote
# MCP clients (which negotiate OAuth) can connect — secure it before real
# multi-user use (Google OAuth), and keep the URL private. See DEPLOY.md.
set -euo pipefail

PROJECT="${GCP_PROJECT_ID:?set GCP_PROJECT_ID}"
REGION="${REGION:-asia-northeast3}"
SERVICE="${SERVICE:-kakao-keywordad-mcp}"
# OAuth login-on-connect (Kakao business-auth as IdP) is the hosted mode.
FIRESTORE_DB="${KAKAO_OAUTH_FIRESTORE_DATABASE:-kakao-keywordad-oauth}"

echo "▶ Deploying ${SERVICE} to ${PROJECT}/${REGION} (source build)…"
# GCP_PROJECT_ID + KAKAO_OAUTH_FIRESTORE_DATABASE enable the Firestore-backed
# OAuth store so redeploys REUSE the Kakao business token instead of re-minting
# one (avoids KOE236 token-issuance-cap pileup). Runtime SA needs
# roles/datastore.user on the project (see DEPLOY.md). Uses a SEPARATE Firestore
# DB from the Moment MCP so the two servers' OAuth state stays isolated.
gcloud run deploy "${SERVICE}" \
  --project "${PROJECT}" \
  --region "${REGION}" \
  --source . \
  --allow-unauthenticated \
  --max-instances 1 \
  --set-env-vars "KAKAO_MCP_TRANSPORT=http,KAKAO_AUTH_MODE=oauth,KAKAO_RESOURCE_IDS=keyword:*,GCP_PROJECT_ID=${PROJECT},KAKAO_OAUTH_FIRESTORE_DATABASE=${FIRESTORE_DB}" \
  --set-secrets "KAKAO_REST_API_KEY=kakao-kw-rest-api-key:latest,KAKAO_BUSINESS_CLIENT_SECRET=kakao-kw-business-secret:latest,KAKAO_MCP_ACCESS_TOKEN=kakao-kw-access-token:latest,KAKAO_MCP_OAUTH_JWT_KEY=kakao-kw-oauth-jwt:latest"

# Learn the deployed URL, then set the OAuth base/callback to it.
URL=$(gcloud run services describe "${SERVICE}" --project "${PROJECT}" --region "${REGION}" --format='value(status.url)')
gcloud run services update "${SERVICE}" --project "${PROJECT}" --region "${REGION}" \
  --update-env-vars "PUBLIC_BASE_URL=${URL},KAKAO_REDIRECT_URI=${URL}/auth/kakao/callback" >/dev/null

echo "✅ Done."
echo "   MCP endpoint : ${URL}/mcp"
echo "   Web login    : ${URL}/auth/kakao/login?key=<gate-token>"
echo "   ⚠ Register ${URL}/auth/kakao/callback in the Kakao app [비즈니스 인증]>[리다이렉트 URI]."
echo "   ⚠ --max-instances 1: in-memory session (re-login after redeploy/cold start)."
