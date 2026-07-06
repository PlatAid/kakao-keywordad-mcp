# Roadmap — Kakao Keyword Ads MCP

개발 내역과 향후 과제. 자매 프로젝트 `KAKAOMomentMCP`(카카오모먼트)와 로그인 스택을 공유한다.

## ✅ 완료

- **읽기 툴 21종 + 리소스 2종** — 디스커버리/계정/캠페인/광고그룹/키워드/소재/리포트, 키워드 품질지수.
- **인증 모델** — 사용자별 비즈니스 토큰(런타임 값, `.env` 미저장). 앱 발급 자격증명만 `.env`. scope `keyword_management`.
- **OAuth 로그인-온-커넥트** (`KAKAO_AUTH_MODE=oauth`) — FastMCP `OAuthProxy`, IdP=카카오 비즈니스 인증.
  구글/네이버 MCP와 동일한 "로그인 베이스". 〔모먼트 MCP와 공유〕
- **OAuth 상태 Firestore 영속화** — 재배포해도 토큰 재사용(재발급 없음) → KOE236(발급 개수 한도) 방지.
  토큰 폐기 시 카카오 `/v1/business/revoke` 연동. DB `kakao-keywordad-oauth`(모먼트와 별도로 격리).
- **세션 로그인 모드**(로컬/stdio) 병행 — `login`/`use_account`.
- **Cloud Run 배포 + 라이브 검증** — Secret Manager, `--max-instances 1`.

## 🔜 향후 과제

- [ ] **지표 필드 라이브 확정** — 리포트 지표(spending/impCnt/clickCnt/ccnt 등)·전환 필드명을 실집행 계정으로 확정해 glossary 반영.
- [ ] **키워드 품질지수 활용 리포트** — 품질지수×성과 교차 인사이트 툴.
- [ ] min-instances / 오토스케일 정책, 관측성·감사 로그.
- [ ] 리포트 기간 합계 모드(현재 일별 행), 에러코드 사용자 메시지 매핑.

## 알려진 제약 / 함정

- **KOE236**(토큰 발급 개수 초과): Firestore 영속화로 해소. 누적분은 카카오계정 [비즈니스 인증 동의 관리]에서 철회.
- 리포트 파라미터명은 **`metricsGroups`(복수)**, 하위 레벨은 **`campaignId` 필수**(모먼트는 `metricsGroup` 단수 + 반복 ID).
- 비용 필드는 **`spending`**(모먼트는 `cost`).
