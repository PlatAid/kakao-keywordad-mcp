# 카카오 키워드광고(검색광고) MCP — 설계/기획서

> 목표: 카카오 키워드광고(Kakao Keyword Ads, 검색광고) 데이터를 **회사 구성원 여러 명이** 하나의
> 호스팅된 MCP 서버(GCP Cloud Run)로 **조회·분석·리포트** 위주로 사용. 쓰기는 후순위.
>
> **자매 프로젝트 `KAKAOMomentMCP`를 그대로 계승**한다. 카카오모먼트와 **인증 체계가 완전히 동일**
> (비즈니스 토큰)하므로 `auth.py`/`config.py`/`accounts.py`/`kakao_client.py`/발급 헬퍼는 거의
> 그대로 재사용하고, **호스트·엔드포인트·계층**만 검색광고에 맞게 교체했다.

---

## 0. 핵심 설계 결정 (요약)

| 항목 | 결정 | 근거 |
|------|------|------|
| 언어/프레임워크 | **Python + FastMCP** | 네이버·모먼트 MCP와 동일 스택 |
| 트랜스포트 | 로컬=stdio, 운영=**streamable-HTTP** | 회사 구성원 다수 원격 접속 |
| 기본 모드 | **읽기 전용** | 시장 표준 안전 기본값. 쓰기는 플래그 뒤로 |
| 멀티계정 | **`account_id`를 매 호출 인자로** + 서버측 레지스트리 | 공통 stateless 패턴 |
| 인증 | **사용자별 비즈니스 토큰**(장수명, refresh 없음) + `adAccountId` 헤더 | 모먼트와 동일. scope만 `keyword_management` |
| 키 관리 | 비즈니스 토큰·계정ID는 **런타임 인자**(저장 안 함); `.env`엔 **앱 발급 자격증명만** | 토큰/계정은 사용자마다 바뀜 |
| 리포트 | **동기 REST**(`.../report`) + rate-limit 유의 | 모먼트와 동일 |

> **모먼트 대비 차이**: (1) Host `api.keywordad.kakao.com`, prefix `/openapi/v1`.
> (2) **키워드 계층 추가**(광고그룹↔소재 사이) + **품질지수**(`/keywords/{id}/quality`).
> (3) 소재 경로 `/creatives/basic`. (4) 리포트 레벨에 **KEYWORD** 추가. (5) scope `keyword_management`.
> (6) 타겟/오디언스·채널 프로필 등 모먼트 전용 툴 제거.

---

## 1. 카카오 키워드광고 API 사실관계 (설계 근거)

### 1.1 인증 (모먼트와 동일 — 공식 확인)
- **Base host**: `https://api.keywordad.kakao.com`, prefix `/openapi/v1` (픽셀&SDK는 v2)
- **인증 헤더**: `Authorization: Bearer {비즈니스 토큰}` + `adAccountId: {광고계정 ID}`
- **비즈니스 토큰 = 사용자별**: `/oauth/business/authorize` → `/oauth/business/token`(client_secret=비즈니스
  인증 secret). refresh_token 없음 → 재사용, 401 시 재로그인·재발급. `token_user_id`로 사용자 식별, 접근
  가능 계정은 `kapi.kakao.com/v1/business/tokeninfo`의 `ad_account_ids`가 결정.
- **런타임 전달**: 비즈니스 토큰·광고계정ID는 **`.env`에 저장하지 않고** 매 툴 호출 인자(`business_token`,
  `ad_account_id`)로 받는다. `get_token_info`로 접근 가능 계정 확인 후 하나를 골라 호출.
- **필요 scope**: `keyword_management`(운영·조회). 쓰기용은 `keyword_create`/`keyword_delete`.
- **키 관리**: `.env`엔 **앱 수준 발급 자격증명만**(REST키·비즈니스 secret·redirect_uri). issuance 헬퍼에서만 사용.
- **호스트 맵**: 발급=`kauth.kakao.com/oauth/business/*`; 토큰정보=`kapi.kakao.com/v1/business/*`;
  광고 API=`api.keywordad.kakao.com/openapi/v1`.

### 1.2 데이터 모델
```
AdAccount   adAccountId
 └─ Campaign     campaignId
     └─ AdGroup  adGroupId
         ├─ Keyword  keywordId   (검색어 입찰 단위, 품질지수 보유)
         └─ Creative creativeId  (소재)
```

### 1.3 조회 엔드포인트 (host `api.keywordad.kakao.com`, prefix `/openapi/v1`)

**광고계정**: `GET /adAccounts/pages`, `/adAccounts/{id}`, `/adAccounts/balance`, `/adAccounts/bizRight`
**캠페인**: `GET /campaigns`, `/campaigns/{id}`
**광고그룹**: `GET /adGroups`, `/adGroups/{id}`
**키워드**: `GET /keywords`, `/keywords/{id}`, **`/keywords/{id}/quality`**(품질지수)
**소재**: `GET /creatives/basic`, `/creatives/basic/{id}`
**보고서(동기)**: `GET /adAccounts/report`, `/campaigns/report`, `/adGroups/report`,
  **`/keywords/report`**, `/creatives/report`
  - 기간: `datePreset`(TODAY/YESTERDAY/LAST_7DAY…) 또는 `start`/`end`(yyyyMMdd)
  - `metricsGroup`: BASIC/ADDITION/PIXEL_SDK_CONVERSION (라이브 검증 대상)

### 1.4 지표 필드명 (정규화 대상 — 라이브 검증 필요)
`normalize.py`의 glossary로 원본 필드에 별칭을 붙인다(impressions/clicks/cost/roas 등). 검색광고 특유
지표(평균노출순위, 품질지수 등) 실제 필드명은 라이브 응답으로 확정한다.

---

## 2. MCP 툴 (읽기 20종)

- **계정/디스커버리(5)**: list_accounts, list_ad_accounts, get_ad_account, get_account_balance, get_biz_right
- **엔티티(9)**: list_campaigns·get_campaign / list_adgroups·get_adgroup /
  list_keywords·get_keyword·**get_keyword_quality** / list_creatives·get_creative
- **성과/리포트(6)**: get_{account,campaign,adgroup,keyword,creative}_performance,
  **get_performance_report(level)** — level에 KEYWORD 포함
- **리소스(2)**: metric-glossary, report-dimensions
- **후순위(쓰기, 기본 비활성)**: `KAKAO_WRITE_ENABLED=true`일 때만. scope `keyword_create`/`keyword_delete` 필요.

명명 규칙·`readOnlyHint`·`account_id` 첫 인자 등은 모먼트 MCP와 동일.

---

## 3. 아키텍처 / 모듈

```
kakao_keywordad_mcp/
  server.py           # FastMCP, 툴 등록 + 세션 + 웹 로그인 라우트
  auth.py             # KakaoAuthError
  config.py           # .env 로드 + AppConfig(발급 자격증명)
  accounts.py         # KakaoCredentials (per-call runtime)
  business_auth_api.py# kapi.kakao.com tokeninfo/userinfo + business-auth 토큰 교환
  kakao_client.py     # Bearer+adAccountId httpx, host=api.keywordad.kakao.com
  token_store.py      # 세션 저장소(InMemory/File) — 로그인 토큰/계정 보관
  throttle.py         # rate-limit 스로틀 (P2)
  daterange.py        # 기간 청킹 (P2)
  normalize.py        # 지표 별칭/glossary
scripts/get_business_token.py  # (선택) 로컬 수동 발급
```

### 인증/세션 흐름 (P4 — "로그인 1회, 서버 저장, 재사용")

```
[엔드포인트 접근 게이트]  Authorization: Bearer <KAKAO_MCP_ACCESS_TOKEN>  → /mcp 보호
        │  (또는 다중 사용자 시 Google Workspace OAuth)
        ▼
[웹 로그인]  GET /auth/kakao/login?key=<게이트토큰>
        → kauth.kakao.com/oauth/business/authorize (scope=keyword_management, state)
        → 사용자 카카오 로그인·동의
        → GET /auth/kakao/callback?code&state  (state=CSRF 검증)
        → POST /oauth/business/token (REST키 + 비즈니스 secret)  → 비즈니스 토큰
        → tokeninfo(token_user_id, ad_account_ids) → **세션 저장(token_store)**
        ▼
[MCP 조회]  use_account(ad_account_id) → 데이터 툴(인자 없이) → api.keywordad.kakao.com
```

**두 계층 분리**: 게이트 토큰=엔드포인트 접근(누가), 카카오 비즈니스 토큰=데이터 접근(무엇).
**세션**: 현재 단일 `"default"` 세션(단일 사용자, bearer 게이트 + max-instances 1 전제). 콜백(브라우저)과
MCP 클라이언트가 같은 인스턴스의 default 세션을 공유. 다중 사용자화 시 인증 신원별 세션 키 분리 필요.
**런타임 앱 자격증명**: 콜백의 토큰 교환을 위해 배포 서버가 REST키·비즈니스 secret·redirect_uri를
env로 보유(현재 Cloud Run env; Secret Manager 이전이 하드닝 항목).

---

## 4. 로드맵 / 진행

| 단계 | 내용 | 상태 |
|------|------|------|
| P0~P1 | 읽기 툴(계정·캠페인·광고그룹·키워드·소재·리포트) + 세션 로그인 | ✅ (툴 25종·테스트 40) |
| P2 | rate-limit 스로틀 + 기간 청킹 | ✅ |
| **P4** | HTTP + bearer 게이트 + **웹 로그인 콜백** + Dockerfile + **Cloud Run 배포** | ✅ (배포 완료) |
| **P1(라이브)** | 실 API 응답으로 엔드포인트·파라미터·지표 필드명 확정·보정 | ⏳ 토큰 확보 후 |
| 하드닝 | 세션 Firestore화(멀티인스턴스), secret→Secret Manager, (필요시) 멀티유저 Google OAuth | ⏳ |
| P5(후순위) | 쓰기 툴 (keyword_create/delete scope, draft/confirm) | ⏳ |

**라이브 검증 시 확정할 것**: 엔드포인트 쿼리 파라미터명(campaignId/adGroupId 등), 리포트 metricsGroup/
지표 필드명, 응답 래핑 키(content/data 등), 품질지수 응답 스키마.
