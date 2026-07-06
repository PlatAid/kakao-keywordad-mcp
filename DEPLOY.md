# 배포 (Cloud Run)

> 값은 예시/placeholder입니다. 실제 프로젝트·URL은 배포 시 채워집니다.
> `SERVICE_URL` = 배포 후 나오는 `https://<service>-<hash>.<region>.run.app`.

## 사전 준비

```bash
export GCP_PROJECT_ID=your-gcp-project
export REGION=asia-northeast3            # (선택) 서울
```

민감값을 **Secret Manager**에 생성하고 런타임 SA에 접근권한 부여:
```bash
printf '%s' "<REST_API_KEY>"        | gcloud secrets create kakao-kw-rest-api-key    --data-file=- --replication-policy=automatic
printf '%s' "<BUSINESS_SECRET>"     | gcloud secrets create kakao-kw-business-secret --data-file=- --replication-policy=automatic
printf '%s' "<ENDPOINT_GATE_TOKEN>" | gcloud secrets create kakao-kw-access-token    --data-file=- --replication-policy=automatic
openssl rand -hex 48                | gcloud secrets create kakao-kw-oauth-jwt        --data-file=- --replication-policy=automatic  # OAuth 서명키
# 각 시크릿에 대해:
gcloud secrets add-iam-policy-binding <name> \
  --member="serviceAccount:<PROJECT_NUMBER>-compute@developer.gserviceaccount.com" \
  --role=roles/secretmanager.secretAccessor
```

### Firestore (OAuth 상태 영속화 — KOE236 방지, OAuth 모드 필수)
```bash
gcloud firestore databases create --database=kakao-keywordad-oauth --location=$REGION --type=firestore-native
gcloud projects add-iam-policy-binding $GCP_PROJECT_ID \
  --member="serviceAccount:<PROJECT_NUMBER>-compute@developer.gserviceaccount.com" \
  --role="roles/datastore.user"
```
> 재배포해도 비즈니스 토큰을 재사용(재발급 없음)해 KOE236을 막는다. 자매 모먼트 MCP와 **별도 DB**로 격리.

## 배포

```bash
bash deploy/deploy.sh
```
배포 후 출력되는 `SERVICE_URL`을 확인한다. `KAKAO_REDIRECT_URI`는 스크립트가 자동으로
`${SERVICE_URL}/auth/kakao/callback` 로 설정한다.

> `deploy.sh`는 **OAuth 로그인-온-커넥트 모드**로 배포한다(`KAKAO_AUTH_MODE=oauth`, `KAKAO_RESOURCE_IDS=keyword:*`,
> `GCP_PROJECT_ID`, `KAKAO_OAUTH_FIRESTORE_DATABASE=kakao-keywordad-oauth`, `PUBLIC_BASE_URL`).
> **카카오 앱 [비즈니스 인증]→[리다이렉트 URI]에 `${SERVICE_URL}/auth/callback`(OAuthProxy 콜백) 등록 필수.**
> 클라이언트가 `${SERVICE_URL}/mcp` 연결 시 카카오 로그인이 뜨고, 상태는 Firestore에 저장돼 재배포에도 유지된다.

## 로그인 방법 (세션 모드 — 대체)

### A. 웹 로그인 (권장, 자동)
브라우저에서 접속 → 카카오 로그인·동의 → 서버가 토큰 자동 발급·세션 저장:
```
${SERVICE_URL}/auth/kakao/login?key=<ENDPOINT_GATE_TOKEN>
```
- **사전 등록 필수**: 카카오 앱 **[비즈니스 인증] → [리다이렉트 URI]** 에
  `${SERVICE_URL}/auth/kakao/callback` 등록.
- 성공 페이지에 token_user_id·접근 가능 계정 표시. 링크로 라이브 검증(`/auth/kakao/verify?key=...`) 가능.

### B. 수동 (로컬 헬퍼) — 선택
`scripts/get_business_token.py`로 토큰 발급 후 MCP `login(business_token=...)` 툴에 전달.
(이 경우 `http://localhost` 류 리다이렉트 URI 별도 등록.)

## MCP 클라이언트 연결

원격 MCP(streamable-HTTP) 커넥터로 `${SERVICE_URL}/mcp` 를 등록. 웹 로그인(A) 후:
```
session_status()                 # 로그인 확인
get_token_info()                 # 접근 가능 광고계정(ad_account_ids)
use_account(ad_account_id=<선택>)
get_keyword_performance(date_preset="LAST_7DAY")   # 이후 인자 없이
```

## Cloud Run 환경변수

| 변수 | 소스 | 용도 |
|------|------|------|
| `KAKAO_MCP_TRANSPORT=http` | env | HTTP 트랜스포트 |
| `KAKAO_REDIRECT_URI` | env | `${SERVICE_URL}/auth/kakao/callback` |
| `KAKAO_REST_API_KEY` | Secret Manager `kakao-kw-rest-api-key` | 비즈니스 토큰 발급 client_id |
| `KAKAO_BUSINESS_CLIENT_SECRET` | Secret Manager `kakao-kw-business-secret` | 콜백 토큰 교환 (비즈니스 인증 secret) |
| `KAKAO_MCP_ACCESS_TOKEN` | Secret Manager `kakao-kw-access-token` | 웹 로그인/검증 `?key=` (+ `KAKAO_MCP_GATE_MCP=1` 시 /mcp bearer 게이트) |

시크릿 rotate: `gcloud secrets versions add <name> --data-file=-` 후 새 리비전 배포.

## 인증 계층

| 계층 | 무엇 | 방식 |
|------|------|------|
| `/mcp` 엔드포인트 | MCP 클라이언트 접속 | **기본 개방(무인증)** — 원격 커넥터(claude.ai)는 정적 bearer를 못 쓰고 OAuth를 협상하므로, 게이트 시 연결 실패. 헤더 지원 클라이언트만 쓸 땐 `KAKAO_MCP_GATE_MCP=1`로 bearer 게이트 |
| `/auth/kakao/*` | 로그인/검증 개시 | `?key=<ENDPOINT_GATE_TOKEN>` |
| 데이터 접근 | 무슨 광고 데이터 | 카카오 비즈니스 토큰 (웹 로그인 → 세션) |

> ⚠ **보안**: `/mcp`가 개방된 상태로 로그인하면, URL을 아는 사람이 그 세션(토큰)으로 조회 가능하다.
> **URL을 공개 저장소/외부에 노출하지 말 것.** 다중 사용자 실서비스는 Google Workspace OAuth로
> per-user 세션을 분리하는 것을 권장한다.

## 남은 강화 (follow-up)

- ✅ **OAuth 로그인-온-커넥트 + Firestore 영속화** — 완료(재배포 시 토큰 재사용). 토큰 폐기는 카카오 `/v1/business/revoke` 연동.
- [ ] 메시지형/전환 지표 라이브 확정, 리포트 기간 합계 모드, 관측성·감사 로그 (모먼트 MCP ROADMAP과 공유).
