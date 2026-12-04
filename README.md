# ARKAON Promotion Engine — 개발용 모의 홍보 배포 엔진

지역 **전국**, 캠페인 기간 **30일**, **게시장소별 허용 주기**, 기본 **유료 광고비 0원**.

현재 별도 브랜치에서 무료/유료 홍보 배포 정책, 예산, 예약 및 모의 결제·게시를 구현합니다.

## 현재 가능한 일
- 무료·유료 게시장소 조건 분리
- 승인된 홍보물의 SHA-256 참조 검증
- 모의 일정 계획, 허용 주기/중복 게시 검사
- 유료 승인·예산 예약·모의 결제·모의 게시·장부 갱신
- 실패 시 예산 예약 해제, 실결제 및 실게시 차단

## 실행
```shell
python -m pip install -e '.[test]'
python -m pytest -q
```

외부 API, 카드번호, 결제정보, 실제 계정 정보는 사용하지 않습니다. `MOCKPAY-*`, `MOCKPOST-*`는 **모의 시험 결과**입니다.

**PRODUCT_IMPLEMENT_HOLD 유지. main 병합·운영 배포·실제 광고·결제·게시 금지.**

세부 기준: [docs/DEVELOPMENT_PLAN.md](docs/DEVELOPMENT_PLAN.md)
